# Releases
Unreleased: foundation prototype. No production release yet. Use semantic versioning after verified integration.
- Unreleased: Postgres (Neon) storage when `DATABASE_URL` or `POSTGRES_URL` is set; SQLite remains the default.
- Unreleased: login throttling (5 failures per IP, 20 per account, 15-minute lockout), "Sign out everywhere" and session revocation on account changes, customer logo and favicon uploads, recording deletion.
