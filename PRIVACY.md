# Privacy

WMCL runs entirely on the user's own machine. There is no WMCL server, no
account system of its own, no telemetry, no analytics and no advertising.

## What is stored locally

Everything lives in the data directory (`~/.local/share/wmcl` by default, or
whatever `WMCL_HOME` points at):

| File | Contents |
| --- | --- |
| `accounts.json` | For each account that has signed in: Minecraft UUID, player name, XUID, Minecraft access token, Microsoft refresh token, expiry time, and the client ID that issued it. Mode `0600`, readable only by the user. |
| `cache/` | Skin PNGs and texture JSON fetched from Mojang, so the avatar doesn't need a network round trip every launch. |
| `settings.json` | User preferences (memory, Java path, theme, language…). |
| `versions/`, `libraries/`, `assets/`, `runtime/`, `instances/` | Game files, downloaded for the signed-in user. |

Passwords, cookies, recovery information and verification codes are **never**
typed into WMCL and never stored: sign-in happens on Microsoft's own page through
the device-code flow.

## What is sent, and where

Only what the protocol requires, only to the services involved in launching the
game the user owns:

- `login.microsoftonline.com` — device-code sign-in and token refresh
- `user.auth.xboxlive.com`, `xsts.auth.xboxlive.com` — Xbox Live / XSTS
- `api.minecraftservices.com` — `login_with_xbox`, `minecraft/profile`
- `sessionserver.mojang.com` — the signed-in player's own skin texture
- Mojang's file endpoints (`piston-meta.mojang.com`, `piston-data.mojang.com`,
  `resources.download.minecraft.net`, `libraries.minecraft.net`) — version
  metadata, jars, libraries and assets
- optional mirrors (`bmclapi2.bangbang93.com`, plus university mirrors) and
  loader repositories (`maven.fabricmc.net`, `maven.neoforged.net`,
  `maven.minecraftforge.net`), and `api.adoptium.net` for a Java runtime

Requests carry a `wmcl-launcher/<version>` user agent and nothing else that
identifies the machine. There is no device fingerprinting, no unique install ID,
and no crash or usage reporting; crash summaries are generated locally and stay
local.

## What is never done

- Tokens are never uploaded, never sent to a third party, and never shared
  between users.
- No account data is collected for analytics, profiling, or sale.
- No passwords, session cookies or verification codes are ever requested or
  stored.
- No content is uploaded on the user's behalf.

## Removing your data

- `wmcl logout` deletes the local account record (tokens included).
- Deleting the data directory removes everything WMCL ever wrote.

Mojang's and Microsoft's own privacy policies apply to the services they operate.

Contact: gzmn@vip.qq.com
