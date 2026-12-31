-- Token hygiene: last-used tracking, optional expiry, and leftover identity
-- on already-retired agents. Existing rows keep NULL timestamps until used
-- or reissued. Only hashes remain stored; plaintext tokens are never written.

ALTER TABLE agents ADD COLUMN bot_token_last_used_at TEXT;
ALTER TABLE agents ADD COLUMN bot_token_expires_at TEXT;

UPDATE agents
SET bot_token_hash = NULL,
    bot_token_revoked_at = COALESCE(bot_token_revoked_at, updated_at),
    bot_token_expires_at = NULL
WHERE status = 'retired'
  AND bot_token_hash IS NOT NULL
  AND bot_token_hash != '';

UPDATE bot_claims
SET status = 'rejected',
    resolved_at = COALESCE(resolved_at, created_at),
    resolved_by = COALESCE(resolved_by, 'admin')
WHERE status IN ('pending', 'approved')
  AND agent_id IN (SELECT agent_id FROM agents WHERE status = 'retired');
