"""Auth-related constants shared by service and utils (avoids circular imports)."""

AUTO_LOGIN_WARNING = "In v2.0, LANGFLOW_SKIP_AUTH_AUTO_LOGIN will be removed. Please update your authentication method."
AUTO_LOGIN_ERROR = (
    "Since v1.5, LANGFLOW_AUTO_LOGIN requires a valid API key. "
    "Set LANGFLOW_SKIP_AUTH_AUTO_LOGIN=true to skip this check. "
    "Please update your authentication method."
)
AUTO_LOGIN_SESSION_WARNING = (
    "LANGFLOW_AUTO_LOGIN is enabled: /auto_login is issuing a superuser session "
    "without credentials. Disable AUTO_LOGIN and create a real superuser for any "
    "non-local or shared deployment."
)
# Set on both tokens of a session that /auto_login issued. The JWT signature covers it, and a
# refresh carries it over, so the session stays distinguishable from one a person signed in to.
AUTO_LOGIN_SESSION_CLAIM = "auto_login"
