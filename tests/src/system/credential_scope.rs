/*
 * SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>
 *
 * SPDX-License-Identifier: AGPL-3.0-only OR LicenseRef-SEL
 */

use crate::utils::{account::Account, jmap::JmapUtils, server::TestServerBuilder};
use jmap_proto::error::set::SetErrorType;
use registry::schema::{
    prelude::{ObjectType, Property},
    structs,
};
use serde_json::json;
use types::id::Id;

const PASSWORD: &str = "the original strong password";
const NEW_PASSWORD: &str = "a password chosen by someone else";
const OTP_URL: &str = concat!(
    "otpauth://totp/Example:user@example.org?",
    "secret=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP&issuer=Example"
);

#[tokio::test(flavor = "multi_thread")]
async fn secondary_credential_set_stays_within_its_type() {
    let test = TestServerBuilder::new("credential_scope_test")
        .await
        .with_http_listener(19059)
        .await
        .build()
        .await;

    let admin = test.account("admin");
    let user = admin
        .create_user_account("user@example.org", PASSWORD, "User", &[], vec![])
        .await;
    let password_id = admin
        .registry_get::<structs::Account>(user.id())
        .await
        .into_user()
        .unwrap()
        .password_credential()
        .unwrap()
        .credential_id;

    let response = user
        .registry_create([structs::AppPassword {
            description: "Mail client".to_string(),
            ..Default::default()
        }])
        .await;
    let app_password = response.created(0);
    let app_password_id = app_password.object_id();
    assert_ne!(app_password_id, password_id);
    let app_password_user = credential_user(&user, app_password.text_field("secret"));
    assert_eq!(auth_status(&app_password_user).await, 200);

    // Secondary credential calls cannot overwrite or destroy the account password
    for session in [&user, &app_password_user] {
        session
            .registry_update_object_expect_err(
                ObjectType::AppPassword,
                password_id,
                json!({ Property::Secret: NEW_PASSWORD }),
            )
            .await
            .assert_type(SetErrorType::NotFound);
    }
    for object_type in [ObjectType::AppPassword, ObjectType::ApiKey] {
        user.registry_destroy_object_expect_err(object_type, password_id)
            .await
            .assert_type(SetErrorType::NotFound);
    }
    assert_eq!(auth_status(&user).await, 200);
    assert_eq!(
        auth_status(&credential_user(&user, NEW_PASSWORD)).await,
        401
    );

    // An API key update or destroy cannot reach an app password
    user.registry_update_object_expect_err(
        ObjectType::ApiKey,
        app_password_id,
        json!({ Property::Description: "Renamed" }),
    )
    .await
    .assert_type(SetErrorType::NotFound);
    user.registry_destroy_object_expect_err(ObjectType::ApiKey, app_password_id)
        .await
        .assert_type(SetErrorType::NotFound);
    assert_eq!(auth_status(&app_password_user).await, 200);

    // An app password can still be updated through its own type
    user.registry_update_object(
        ObjectType::AppPassword,
        app_password_id,
        json!({ Property::Description: "Renamed mail client" }),
    )
    .await;

    // Enable TOTP through the account password, which requires the current secret
    user.registry_update_object(
        ObjectType::AccountPassword,
        Id::singleton(),
        json!({
            Property::CurrentSecret: PASSWORD,
            Property::OtpAuth: { "otpUrl": OTP_URL }
        }),
    )
    .await;
    assert_eq!(auth_status(&user).await, 402);

    // An API key update cannot clear the account's TOTP
    app_password_user
        .registry_update_object_expect_err(
            ObjectType::ApiKey,
            password_id,
            json!({ Property::OtpAuth: null }),
        )
        .await
        .assert_type(SetErrorType::NotFound);
    assert_eq!(auth_status(&user).await, 402);
    assert_eq!(auth_status(&app_password_user).await, 200);
}

fn credential_user(user: &Account, secret: &str) -> Account {
    let mut account = Account::new(
        user.name(),
        secret.to_string().leak(),
        user.emails(),
        user.description(),
        user.id(),
    );
    account.http_listener_port = user.http_listener_port;
    account
}

async fn auth_status(account: &Account) -> u16 {
    account
        .http_get_raw(&format!("{}/jmap/session", account.base_url()), None)
        .await
        .status
}
