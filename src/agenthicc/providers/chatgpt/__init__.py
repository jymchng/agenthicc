"""Sign in with ChatGPT plan usage (PRD-268, steps 0 to 2).

This package holds the credential half of the ``chatgpt`` provider: the local
per-account credential store, the loopback PKCE login with dynamic client
registration, serialized token refresh, logout and revocation, and the
background-use consent record. It has no transport and ``chatgpt`` is not a
selectable model provider yet (PRD-268 section 12.2, steps 3 to 5).

Nothing is imported here, so importing :mod:`agenthicc.providers.chatgpt` adds
no module to a session that does not sign in.
"""
