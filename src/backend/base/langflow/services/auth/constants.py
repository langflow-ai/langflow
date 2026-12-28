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
# On both tokens of a native login session: true when /auto_login issued it, false when a person
# signed in. The JWT signature covers it, and a refresh carries it over.
AUTO_LOGIN_SESSION_CLAIM = "auto_login"
