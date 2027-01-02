/*
 * SPDX-License-Identifier: AGPL-3.0-only
 */

use crate::{Server, auth::AccountCache};
use registry::schema::structs::Account;
use std::sync::Arc;
use trc::AddContext;

/// Finds the accounts an owner's items may be newly shared with: those with an
/// address in a domain in which the owner has one too.
pub struct Grantees<'x> {
    server: &'x Server,
    owner_id: u32,
    owner: Option<Arc<AccountCache>>,
}

impl<'x> Grantees<'x> {
    pub fn of(server: &'x Server, owner_id: u32) -> Self {
        Self {
            server,
            owner_id,
            owner: None,
        }
    }

    /// Returns `None` alike for an account that does not exist and for one
    /// outside the owner's domains.
    pub async fn find(&mut self, account_id: u32) -> trc::Result<Option<Arc<AccountCache>>> {
        self.lookup(account_id)
            .await
            .map(|(_, grantee)| grantee)
            .caused_by(trc::location!())
    }

    /// As `find`, for an id the client sent. The account cache does not keep
    /// missing ids, so a refused account is read from the store as well: answers
    /// from the cache would tell it from a missing one by their time.
    pub async fn find_by_id(&mut self, account_id: u32) -> trc::Result<Option<Arc<AccountCache>>> {
        let (exists, grantee) = self.lookup(account_id).await.caused_by(trc::location!())?;
        if exists && grantee.is_none() {
            self.server
                .registry()
                .object::<Account>(account_id.into())
                .await
                .caused_by(trc::location!())?;
        }
        Ok(grantee)
    }

    async fn lookup(&mut self, account_id: u32) -> trc::Result<(bool, Option<Arc<AccountCache>>)> {
        let owner = match &self.owner {
            Some(owner) => owner,
            None => self.owner.insert(self.server.account(self.owner_id).await?),
        };
        let account = self.server.try_account(account_id).await?;
        Ok((
            account.is_some(),
            account.filter(|account| account.shares_domain_with(owner)),
        ))
    }
}

impl AccountCache {
    fn shares_domain_with(&self, other: &AccountCache) -> bool {
        self.addresses.iter().any(|address| {
            other
                .addresses
                .iter()
                .any(|other| other.domain_id == address.domain_id)
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::auth::EmailAddress;

    fn account(domain_ids: &[u32]) -> AccountCache {
        AccountCache {
            addresses: domain_ids
                .iter()
                .map(|domain_id| EmailAddress::new("user", *domain_id))
                .collect(),
            ..Default::default()
        }
    }

    #[test]
    fn grantee_needs_an_address_in_a_domain_of_the_owner() {
        for (owner, grantee, allowed) in [
            (&[1][..], &[1][..], true),
            (&[1], &[2, 1], true),
            (&[2, 1], &[1], true),
            (&[3, 1], &[2, 1], true),
            (&[1], &[2], false),
            (&[1, 3], &[2, 4], false),
            (&[1], &[], false),
            (&[], &[1], false),
            (&[], &[], false),
        ] {
            assert_eq!(
                account(grantee).shares_domain_with(&account(owner)),
                allowed,
                "owner in {owner:?}, grantee in {grantee:?}"
            );
        }
    }
}
