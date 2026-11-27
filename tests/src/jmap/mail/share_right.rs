/*
 * SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>
 *
 * SPDX-License-Identifier: AGPL-3.0-only OR LicenseRef-SEL
 */

use crate::utils::{
    account::Account,
    jmap::{JmapResponse, JmapUtils},
    server::TestServerBuilder,
};
use jmap_proto::error::set::SetErrorType;
use serde_json::{Value, json};
use types::id::Id;

#[tokio::test(flavor = "multi_thread")]
async fn share_with_pointer_patch_needs_share_right() {
    let test = TestServerBuilder::new("mailbox_share_right_test")
        .await
        .with_http_listener(19060)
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
    let third = admin
        .create_user_account(
            "third@example.org",
            "third strong password",
            "Third",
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
    update(
        &owner,
        &owner,
        mailbox_id,
        json!({
            "shareWith": {
                sharee.id_string(): { "mayReadItems": true, "mayRename": true }
            }
        }),
    )
    .await
    .updated_id(mailbox_id);
    let initial_share_with = share_with(&owner, mailbox_id).await;

    // The sharee holds the rename right but not the share right
    update(
        &sharee,
        &owner,
        mailbox_id,
        json!({ "name": "Renamed folder" }),
    )
    .await
    .updated_id(mailbox_id);
    for patch in [
        json!({ format!("shareWith/{}", third.id_string()): { "mayReadItems": true } }),
        json!({ format!("shareWith/{}/mayShare", sharee.id_string()): true }),
        json!({
            "shareWith": {
                sharee.id_string(): { "mayReadItems": true, "mayRename": true, "mayShare": true }
            }
        }),
    ] {
        update(&sharee, &owner, mailbox_id, patch)
            .await
            .not_updated(&mailbox_id.to_string())
            .to_set_error()
            .assert_type(SetErrorType::Forbidden);
    }
    assert_eq!(share_with(&owner, mailbox_id).await, initial_share_with);

    // Once granted the share right, the sharee can patch the permissions
    update(
        &owner,
        &owner,
        mailbox_id,
        json!({ format!("shareWith/{}/mayShare", sharee.id_string()): true }),
    )
    .await
    .updated_id(mailbox_id);
    update(
        &sharee,
        &owner,
        mailbox_id,
        json!({ format!("shareWith/{}", third.id_string()): { "mayReadItems": true } }),
    )
    .await
    .updated_id(mailbox_id);
    assert_eq!(
        share_with(&owner, mailbox_id).await[third.id_string()]["mayReadItems"],
        json!(true)
    );
}

async fn update(caller: &Account, owner: &Account, mailbox_id: Id, patch: Value) -> JmapResponse {
    caller
        .jmap_update_account(
            owner,
            "Mailbox",
            [(mailbox_id, patch)],
            Vec::<(&str, &str)>::new(),
        )
        .await
}

async fn share_with(owner: &Account, mailbox_id: Id) -> Value {
    owner
        .jmap_get("Mailbox", ["shareWith"], [mailbox_id])
        .await
        .list()[0]["shareWith"]
        .clone()
}
