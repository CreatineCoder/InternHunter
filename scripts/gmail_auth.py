"""One-time local Gmail OAuth flow. Prints the refresh token to store as a GitHub secret.

1. Google Cloud console -> create project -> enable Gmail API.
2. OAuth consent screen (External, add yourself as test user) -> Credentials ->
   Create OAuth client ID -> "Desktop app" -> download JSON as client_secret.json.
3. python scripts/gmail_auth.py path/to/client_secret.json
"""
import json
import sys

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


def main() -> None:
    path = sys.argv[1] if len(sys.argv) > 1 else "client_secret.json"
    flow = InstalledAppFlow.from_client_secrets_file(path, SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    info = json.load(open(path))["installed"]
    print("\nStore these as GitHub Actions secrets:\n")
    print("GMAIL_CLIENT_ID     =", info["client_id"])
    print("GMAIL_CLIENT_SECRET =", info["client_secret"])
    print("GMAIL_REFRESH_TOKEN =", creds.refresh_token)


if __name__ == "__main__":
    main()
