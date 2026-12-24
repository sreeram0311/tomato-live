import os

import asyncpg
from dotenv import load_dotenv

load_dotenv()  # reads the .env file


async def create_pool() -> asyncpg.Pool:
    # A pool keeps a few database connections ready to reuse
    return await asyncpg.create_pool(
        os.environ["DATABASE_URL"],
        min_size=0,
        max_size=10,
        max_inactive_connection_lifetime=60,
    )
