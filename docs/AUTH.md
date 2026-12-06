# Login with Active Directory

Users sign in with their **Active Directory** username and password. The service checks the password against AD itself, over LDAP. There is no separate login server. Optionally, Windows domain users are signed in **automatically** through a reverse proxy with Windows Authentication (see [Automatic Windows sign-in](#automatic-windows-sign-in)).

```
Browser ── username + password ──▶ API ── LDAP(S) bind ──▶ Active Directory
   ◀── session cookie (HttpOnly, signed) ──┘   └── reads the user's SIC-* groups
```

- **The password is checked by binding to AD** as the user. It is never stored, and with `ldaps://` it is encrypted on the wire.
- **The session** is a signed token in an HttpOnly cookie. JavaScript can't read it.
  - It ends after `SESSION_IDLE_MINUTES` without use (default 8 hours), and always after `SESSION_MAX_HOURS` (default 12).
  - While the app is in use, the session is renewed every 5 minutes, and the user's roles are looked up again then. A removed role takes effect within 5 minutes.
- **Password guessing:** after `LOGIN_MAX_FAILURES` wrong passwords (default 5), the username is locked for `LOGIN_LOCK_MINUTES` (default 15). The lock applies before AD is asked, so guessing here can't lock the user's AD account.

## Roles

Roles come from AD group membership. Each role includes the ones before it.

| AD group (default name) | Role | Can |
|---|---|---|
| `SIC-Viewers` | `viewer` | Everything read-only: dashboard, images, map, review list, countries, event history |
| `SIC-Operators` | `operator` | Also upload, reprocess, confirm locations on the map, rescan the folder |
| `SIC-Admins` | `admin` | Also manage users, and see event broker status (`/api/v1/events/status`) |

Access can also be **granted in the app**. The administrator searches Active Directory on the **Users** page and gives a person a role, without changing AD groups (see below). A person's access is the higher of the two. With `LDAP_VENDOR=ad`, membership through nested groups counts too.

Someone with neither a group nor a grant is refused at sign-in: "Your account has no access to this application. Ask the administrator for access." When a user confirms a location, their name is recorded in `locationLabel`, e.g. "Confirmed by Bob Operator (bob)".

## The administrator account and the Users page

- **`administrator`** is a local account, not in AD, with the `admin` role. It's created on first start from `SIC_ADMIN_USERNAME` and `SIC_ADMIN_PASSWORD` in `.env`; the default password is `123456`.
  - **Change the password after the first sign-in:** click your name (top right), then *Change password*. The `.env` value is used only when the account is created.
  - A local account takes precedence over an AD account with the same name, so the AD built-in `Administrator` can't sign in here.
  - Lost the password? Run `python -m app.auth.manage set-password administrator` on the server (in Docker: `docker compose exec backend python -m app.auth.manage set-password administrator`).
- **Users page** (`/users`, admins only):
  - Search by name, Windows username or e-mail. The search queries AD live, so it also finds people who have never signed in.
  - Pick *Viewer*, *Operator* or *Admin* and press *Grant*. The person can then sign in with their Windows account.
  - *People with access* lists the local accounts, everyone in a `SIC-*` group, and everyone granted a role here. It shows where each person's access comes from. Only roles granted here can be changed here; AD group membership is managed in AD.
  - You can't change your own access, so you can't lock yourself out. A grant for someone who has left AD can still be removed.
- **Where grants are stored:** the `user_access` table, in the application's database.

## Development

`docker compose up -d` starts `openldap`, a small directory standing in for AD (`dev/ldap/`). Sample users, all with password `Passw0rd!`:

| User | Group | Role |
|---|---|---|
| alice | SIC-Admins | admin |
| bob | SIC-Operators | operator |
| carol | SIC-Viewers | viewer |
| dave | none | no access, until granted on the Users page |

- **`administrator` / `123456`** works too.
- **`AUTH_ENABLED=false`** switches login off: everything is open.

## Production with your Active Directory

### 1. What to ask the AD team for

| Item | Example |
|---|---|
| Domain controllers (LDAPS) | `ldaps://dc1.corp.example.com:636`, `ldaps://dc2.corp.example.com:636`. Use LDAPS: plain `ldap://` sends passwords unencrypted. |
| Read-only service account to search the directory | `CN=svc-sic-ldap,OU=Service Accounts,DC=corp,DC=example,DC=com` and its password |
| Where users are | `OU=Users,DC=corp,DC=example,DC=com` (the search includes sub-OUs) |
| Where the role groups are | `OU=Groups,DC=corp,DC=example,DC=com` |
| Three groups, with members | `SIC-Viewers`, `SIC-Operators`, `SIC-Admins`, or your own names |
| The internal CA certificate (PEM) | So the service trusts the domain controllers' LDAPS certificates |
| A DNS name and TLS certificate for the app | `satellite.corp.example.com` |

### 2. Configure `.env`

```bash
AUTH_ENABLED=true
SECRET_KEY=<long random string>      # python -c "import secrets; print(secrets.token_urlsafe(48))"
SIC_ADMIN_PASSWORD=<initial password; change it in the app afterwards>

LDAP_VENDOR=ad
LDAP_URL=ldaps://dc1.corp.example.com:636,ldaps://dc2.corp.example.com:636   # tried in order
LDAP_BIND_DN=CN=svc-sic-ldap,OU=Service Accounts,DC=corp,DC=example,DC=com
LDAP_BIND_PASSWORD=<service account password>
LDAP_USERS_DN=OU=Users,DC=corp,DC=example,DC=com
LDAP_USERNAME_ATTRIBUTE=sAMAccountName
LDAP_USER_OBJECT_CLASS=person
LDAP_USER_FILTER=(!(userAccountControl:1.2.840.113556.1.4.803:=2))     # skip disabled accounts
LDAP_GROUPS_DN=OU=Groups,DC=corp,DC=example,DC=com
LDAP_GROUP_OBJECT_CLASS=group
LDAP_CA_FILE=/config/corp-ca.pem      # the internal CA, as a PEM file
SIC_GROUP_VIEWERS=SIC-Viewers
SIC_GROUP_OPERATORS=SIC-Operators
SIC_GROUP_ADMINS=SIC-Admins
```

- **The CA file:** in Docker, put it in `config/` (mounted at `/config`). Without Docker, use any path the service can read.
- **Users may type** `jdoe`, `CORP\jdoe` or `jdoe@corp.example.com`; all mean `jdoe`.

### 3. TLS

Passwords are typed into the login form, so **the site must use HTTPS**. Terminate TLS in front of the app (IIS, a load balancer or Nginx) with a certificate from your internal CA, and pass `X-Forwarded-Proto: https`. The session cookie is then marked `Secure` (`SESSION_COOKIE_SECURE=auto`; set `always` to force it).

### 4. Check

1. Sign in as `administrator`, change the password, and open **Users**. Searching for a colleague proves the service account and `LDAP_USERS_DN` are right. *People with access* should list the members of the `SIC-*` groups.
2. Sign in with your own Windows username and password.
3. If something fails, the backend log says why: for example "cannot connect as the service account", or "Failed sign-in for jdoe".

| Symptom | Usual cause |
|---|---|
| "Active Directory cannot be reached" | Wrong `LDAP_URL`, firewall (port 636), or the CA isn't trusted: set `LDAP_CA_FILE` |
| Users page: "cannot connect as the service account" | Wrong `LDAP_BIND_DN` or password, or the account is locked or expired |
| Search finds nobody | `LDAP_USERS_DN` too narrow, or `LDAP_USER_FILTER` too strict |
| Signs in but "no access" | Not in a `SIC-*` group under `LDAP_GROUPS_DN` (check the group names), and no grant |

## Automatic Windows sign-in

Domain users then open the app and are signed in without typing their password. The Windows part is done by a **reverse proxy with Windows Authentication** in front of the app. The service trusts the proxy's word about who the user is.

1. The browser opens `https://satellite.corp.example.com`. The app calls `GET /api/v1/auth/sso`.
2. On that one path, the proxy demands Windows Authentication (Kerberos or NTLM). The browser answers silently for domain users.
3. The proxy forwards the request to the API with the user in the `X-Remote-User` header (`SSO_HEADER`), for example `CORP\jdoe`.
4. The API accepts the header **only from the proxy's address** (`SSO_TRUSTED_PROXIES`). It looks the user up in AD for their name and groups, and starts the session.

If automatic sign-in fails, for example outside the domain, the login form is shown. After *Sign out*, the app doesn't sign back in automatically; there's a *Sign in automatically with Windows* button instead.

**`.env`:**
```bash
SSO_TRUSTED_PROXIES=10.20.0.15          # the proxy's address as the API sees it; or a network, 10.20.0.0/28
SSO_HEADER=X-Remote-User
```

> The proxy must **always set or overwrite** the header on `/api/v1/auth/sso`, and the API must not be reachable directly by users: anyone who can send requests from a trusted address can claim to be anyone.

**IIS (Windows Server)**, with *URL Rewrite* and *Application Request Routing*:
1. Serve the frontend (`dist/`) as the site. Add a rewrite rule that proxies `api/*` to the backend, for example `http://backend-server:8000/api/{R:1}`.
2. On the path `api/v1/auth/sso` only: disable *Anonymous Authentication*, enable *Windows Authentication*. Everything else stays anonymous.
3. Allow the server variable `HTTP_X_REMOTE_USER` in URL Rewrite, and set it on the proxy rule to `{LOGON_USER}`.
4. Join the IIS server to the domain. Kerberos then works for `https://satellite.corp.example.com` once the AD team has registered `HTTP/satellite.corp.example.com` as an SPN for the app pool's account (or for the computer account).

**Apache or Nginx on Linux:** Apache with `mod_auth_gssapi` on `/api/v1/auth/sso`, using a keytab for `HTTP/satellite.corp.example.com`, and `RequestHeader set X-Remote-User "%{REMOTE_USER}s"`. Nginx needs the third-party SPNEGO module; Apache is the simpler choice.

**Browsers, through Group Policy:**
- Edge and Chrome: add `https://satellite.corp.example.com` to the **Local intranet** zone, or set the policy `AuthServerAllowlist` to `satellite.corp.example.com`.
- Firefox: set `network.negotiate-auth.trusted-uris` to `https://satellite.corp.example.com`.

| Symptom | Usual cause |
|---|---|
| Browser shows a Windows password prompt | The site isn't in the Intranet zone or allowlist |
| Login form, backend log: "Ignored X-Remote-User from untrusted address" | `SSO_TRUSTED_PROXIES` doesn't contain the address the request comes from (log shows it) |
| Login form, "Windows did not identify you" | The proxy didn't set the header: Windows Authentication not enabled on that path, or the server variable not allowed |
| Works by IP but not by name, or the other way round | Kerberos needs the SPN to match the exact hostname in the address bar |

## Applications calling the API

Other servers, such as the World Map application, use an **API key**.

1. Add the application to `config/api_clients.toml`:
   ```toml
   [[client]]
   name = "world-map"
   role = "viewer"
   key_env = "WORLD_MAP_API_KEY"
   ```
2. Put a random key of at least 24 characters in `.env`: `WORLD_MAP_API_KEY=<key>`. Restart the backend so it reads the new variable. Generate a key with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
3. The application sends the key with every request:
   ```bash
   curl -H "X-API-Key: $WORLD_MAP_API_KEY" https://satellite.corp.example.com/api/v1/images
   ```
   `Authorization: Bearer <key>` works too.

- **Preview and download links** in results (`previewUrl`, `fileUrl`) are signed and work without a key for 1–2 hours. Use them directly in `<img src>`. Fetch the image again for a fresh link.
- **`/api/v1/health`, `/api/v1/auth/config` and `/api/v1/auth/login`** are open; everything else needs a session or a key.
- **The interactive API docs** at `/docs` have an **Authorize** button: paste an API key there. (Signed in to the app in the same browser, its GET requests work without a key.)
- **Pushed events:** to receive events instead of polling, see [EVENTS.md](EVENTS.md).
