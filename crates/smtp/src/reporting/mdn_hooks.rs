/*
 * SPDX-License-Identifier: AGPL-3.0-only
 */

use crate::{core::Session, inbound::milter::Modification, queue::QueueId};
use common::{config::smtp::session::Stage, network::SessionStream};
use mail_auth::AuthenticatedMessage;
use mail_parser::MessageParser;
use utils::DomainPart;

/// What the DATA-stage MTA hooks decided for a read receipt.
pub(crate) enum MdnHookVerdict {
    /// Queue the receipt, with the message as the hooks edited it, if they did.
    Queue(Option<Vec<u8>>),
    /// Report the receipt as sent without queueing it.
    Discard,
    /// Do not send the receipt.
    Reject,
}

impl<T: SessionStream> Session<T> {
    // Read receipts are queued without a DATA stage, so the hooks that see every
    // other message a user sends run here, on the session's envelope and the
    // generated receipt, with their verdict and modifications applied as on the
    // SMTP path. A hook that changes the sender replaces the null return path.
    pub(crate) async fn run_mdn_hooks(
        &mut self,
        raw_message: &[u8],
        queue_id: QueueId,
        return_path: &mut Box<str>,
    ) -> MdnHookVerdict {
        if self.server.core.smtp.session.hooks.is_empty() {
            return MdnHookVerdict::Queue(None);
        }
        let Some(parsed) = MessageParser::new().parse(raw_message) else {
            return MdnHookVerdict::Reject;
        };
        let message = AuthenticatedMessage::from_parsed(
            &parsed,
            raw_message,
            self.server.core.smtp.mail_auth.dkim.strict,
        );
        match self
            .run_mta_hooks(Stage::Data, Some(&message), Some(queue_id))
            .await
        {
            Ok(modifications) if modifications.is_empty() => MdnHookVerdict::Queue(None),
            Ok(modifications) => {
                let changes_sender = modifications
                    .iter()
                    .any(|m| matches!(m, Modification::ChangeFrom { .. }));
                let edited = self
                    .data
                    .apply_milter_modifications(modifications, &message);
                if changes_sender && let Some(mail_from) = &self.data.mail_from {
                    *return_path = mail_from.address.to_lowercase_address(false).into();
                }
                MdnHookVerdict::Queue(edited)
            }
            // A discard answers 250 without queueing, as on the SMTP path.
            Err(response) if response.message.starts_with('2') => MdnHookVerdict::Discard,
            Err(_) => MdnHookVerdict::Reject,
        }
    }
}
