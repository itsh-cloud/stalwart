/*
 * SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>
 *
 * SPDX-License-Identifier: AGPL-3.0-only OR LicenseRef-SEL
 */

use crate::utils::{
    account::Account,
    imap::{ImapConnection, Type},
    jmap::JmapUtils,
    server::TestServerBuilder,
};
use imap_proto::ResponseType;
use jmap_proto::error::set::SetErrorType;
use registry::schema::structs::Imap;
use serde_json::json;

const IMAP_PORT: u16 = 19062;
const KEYWORD: &str = "x))\r\n* OK [ALERT] injected";
const MAILBOX_NAME: &str = "Evil\r\n* 3 EXISTS";

#[tokio::test(flavor = "multi_thread")]
async fn shared_mailbox_strings_cannot_inject_lines() {
    let test = TestServerBuilder::new("imap_shared_strings_test")
        .await
        .with_http_listener(19061)
        .await
        .with_imap_listener(IMAP_PORT)
        .await
        .with_object(Imap {
            allow_plain_text_auth: true,
            ..Default::default()
        })
        .await
        .build()
        .await;

    let admin = test.account("admin");
    let owner = admin
        .create_user_account(
            "owner@example.org",
            "owner strong password",
            "Owner",
            &[],
            vec![],
        )
        .await;
    let sharee = admin
        .create_user_account(
            "sharee@example.org",
            "sharee strong password",
            "Sharee",
            &[],
            vec![],
        )
        .await;

    let mailbox_id = owner
        .jmap_create(
            "Mailbox",
            [json!({ "name": "Shared folder" })],
            Vec::<(&str, &str)>::new(),
        )
        .await
        .created_id(0);
    let mut owner_imap = imap_session(&owner).await;
    owner_imap
        .append(
            "Shared folder",
            "From: a@example.org\r\nSubject: hi\r\n\r\nhi",
        )
        .await;
    owner
        .jmap_update(
            "Mailbox",
            [(
                mailbox_id,
                json!({
                    "shareWith": {
                        sharee.id_string(): { "mayReadItems": true, "maySetKeywords": true }
                    }
                }),
            )],
            Vec::<(&str, &str)>::new(),
        )
        .await
        .updated_id(mailbox_id);
    let email_id = owner
        .jmap_query(
            "Email",
            [("inMailbox", mailbox_id.to_string())],
            Vec::<&str>::new(),
            Vec::<(&str, &str)>::new(),
        )
        .await
        .object_ids()
        .next()
        .unwrap();

    // JMAP refuses a keyword that is not an IMAP atom
    for patch in [
        json!({ format!("keywords/{KEYWORD}"): true }),
        json!({ "keywords": { KEYWORD: true } }),
    ] {
        owner
            .jmap_update("Email", [(email_id, patch)], Vec::<(&str, &str)>::new())
            .await
            .not_updated(&email_id.to_string())
            .to_set_error()
            .assert_type(SetErrorType::InvalidProperties);
    }

    // IMAP accepts it, as upstream does, and FLAGS leaves it out
    owner_imap.send_ok("SELECT \"Shared folder\"").await;
    owner_imap
        .send_ok(&format!(
            "STORE 1 +FLAGS ({{{}+}}\r\n{KEYWORD})",
            KEYWORD.len()
        ))
        .await;
    let mut sharee_imap = imap_session(&sharee).await;
    sharee_imap
        .send_ok("SELECT \"Shared Folders/owner@example.org/Shared folder\"")
        .await;
    sharee_imap.send_ok("FETCH 1 (FLAGS)").await;
    let responses = split_responses(sharee_imap.last_raw());
    assert_eq!(responses.len(), 2, "{responses:?}");
    assert!(
        responses[0].starts_with("* 1 FETCH (FLAGS (") && !responses[0].contains("injected"),
        "{responses:?}"
    );

    // A mailbox name holding CRLF reaches the sharee as a literal
    owner
        .jmap_update(
            "Mailbox",
            [(mailbox_id, json!({ "name": MAILBOX_NAME }))],
            Vec::<(&str, &str)>::new(),
        )
        .await
        .updated_id(mailbox_id);
    let mut sharee_imap = imap_session(&sharee).await;
    sharee_imap.send_ok("ENABLE IMAP4rev2").await;
    sharee_imap
        .send_ok("LIST \"\" \"*\" RETURN (STATUS (MESSAGES))")
        .await;
    let responses = split_responses(sharee_imap.last_raw());
    let shared_name = format!("Shared Folders/owner@example.org/{MAILBOX_NAME}");
    let literal = format!("{{{}}}\r\n{shared_name}", shared_name.len());
    for prefix in ["* LIST ", "* STATUS "] {
        assert_eq!(
            responses
                .iter()
                .filter(|response| response.starts_with(prefix) && response.contains(&literal))
                .count(),
            1,
            "{responses:?}"
        );
    }
    assert!(
        responses
            .iter()
            .all(|response| response.starts_with("* LIST ")
                || response.starts_with("* STATUS ")
                || response.starts_with("A1 OK")),
        "{responses:?}"
    );
}

async fn imap_session(account: &Account) -> ImapConnection {
    let mut imap = ImapConnection::connect_to(b"A1 ", format!("127.0.0.1:{IMAP_PORT}")).await;
    imap.assert_read(Type::Untagged, ResponseType::Ok).await;
    imap.authenticate(account.name(), account.secret()).await;
    imap
}

// Splits a server reply into responses, keeping each literal inside its response.
fn split_responses(raw: &[u8]) -> Vec<String> {
    let mut responses = Vec::new();
    let mut start = 0;
    let mut pos = 0;
    while let Some(eol) = raw[pos..].windows(2).position(|w| w == b"\r\n") {
        let line = &raw[pos..pos + eol];
        pos += eol + 2;
        if let Some(len) = line
            .strip_suffix(b"}")
            .and_then(|line| line.rsplit(|&ch| ch == b'{').next())
            .and_then(|len| std::str::from_utf8(len).ok()?.parse::<usize>().ok())
        {
            pos += len;
        } else {
            responses.push(String::from_utf8_lossy(&raw[start..pos - 2]).into_owned());
            start = pos;
        }
    }
    responses
}
