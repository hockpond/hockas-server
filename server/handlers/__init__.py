"""Importing this package registers every packet handler with dispatch.ROUTES."""
from handlers import commands, gameplay, login, progression, shop  # noqa: F401
