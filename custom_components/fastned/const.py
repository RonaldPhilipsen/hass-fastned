"""Constants for the Fastned integration."""

from datetime import timedelta

DOMAIN = "fastned"

BASE_URL = "https://mobile.api.fastned.nl/bff"

# Seconds before a request fails.
REQUEST_TIMEOUT = 15

# Time between two reads of the charging session of an account.
SESSION_INTERVAL = timedelta(seconds=30)
NO_SESSION_INTERVAL = timedelta(minutes=5)

# Time between two reads of the past sessions, and after a read that failed.
HISTORY_INTERVAL = timedelta(hours=1)
HISTORY_RETRY_INTERVAL = timedelta(minutes=5)
# The number of past sessions in one reply. The Fastned app uses the same number.
HISTORY_PAGE_SIZE = 20
# The most replies to read. It stops a server that never sends a last page.
HISTORY_MAX_PAGES = 100

# The login of the Fastned app: a user pool of AWS Cognito behind the Fastned server.
AUTH_URL = f"{BASE_URL}/pub/auth/amplify"
AUTH_CLIENT_ID = "1inq8fag2ao5jdcfc6m440qcft"
# The pool id without its region.
AUTH_POOL = "EmyVnOjrP"

# The field of Tokens that requests with a login send to the server.
# The server rejects the access token with status 401.
API_TOKEN = "id_token"  # noqa: S105 - the name of a field, not a token
# Seconds before the end of a token at which the client gets a new one.
TOKEN_REFRESH_MARGIN = 60
