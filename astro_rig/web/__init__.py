"""The local web page and its HTTP and WebSocket API. No device code."""
from .server import PORT, create_app, serve

__all__ = ["PORT", "create_app", "serve"]
