"""Create the admin account from environment variables (nobody can register as admin)."""
import os

from app.auth import hash_password


async def ensure_admin(pool) -> None:
    email, password = os.getenv("ADMIN_EMAIL", "").lower(), os.getenv("ADMIN_PASSWORD", "")
    if not email or not 8 <= len(password.encode()) <= 72:
        return
    await pool.execute(
        "INSERT INTO users (role, email, password_hash) VALUES ('admin', $1, $2) "
        # A changed password takes effect on restart. Only ever touches an admin account
        "ON CONFLICT (email) DO UPDATE SET password_hash = EXCLUDED.password_hash "
        "WHERE users.role = 'admin'",
        email, await hash_password(password),
    )
