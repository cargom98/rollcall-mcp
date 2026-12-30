-- Claim secrets. Only the SHA-256 hash is stored. verification_code is a
-- non-secret owner check derived from the secret with a separate hash.

ALTER TABLE bot_claims ADD COLUMN claim_secret_hash TEXT;
ALTER TABLE bot_claims ADD COLUMN verification_code TEXT;
