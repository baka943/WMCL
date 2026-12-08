# Terms of use

WMCL is an independent, third-party launcher for Minecraft: Java Edition. It is
not affiliated with, endorsed by, sponsored by or otherwise associated with
Mojang Studios, Microsoft Corporation, or any of their subsidiaries.
"Minecraft" is a trademark of Mojang Synergies AB.

## What this software does

WMCL downloads and launches Minecraft: Java Edition for a player who has signed
in with their own Microsoft account and who owns the game. Authentication uses
Microsoft's official device-code flow, followed by Xbox Live, XSTS and
`login_with_xbox`. There is no other way in: released builds contain no offline,
local-username or demo launch path, and the launch routine refuses to start
without a valid Minecraft access token tied to a verified entitlement.

WMCL does not provide, and does not support, any way to play without owning the
game. It does not use authlib-injector, external authentication servers, or
client IDs belonging to other projects.

## Your responsibilities

- You must own a legitimate copy of Minecraft: Java Edition.
- You must follow the Minecraft End User License Agreement and the rules of any
  server you join. Some servers restrict third-party clients; that is between you
  and the server operator.
- You are responsible for the account you sign in with and for keeping your
  machine secure.

## What WMCL does not do

- It does not bundle, mirror or redistribute Minecraft code or assets. Game files
  are downloaded for you, from the official endpoints, into your own directory.
- It does not offer, sell, resell or enable capes. Only the skin and cape attached
  to the signed-in player's official profile are displayed.
- It does not collect passwords, cookies or verification codes, and does not
  upload your tokens. See `PRIVACY.md`.

## License

The source code is licensed under the GNU General Public License, version 3 or
later. See `LICENSE`. The WMCL name, logo and visual identity are not covered by
that license; see `TRADEMARK.md`.

## No warranty

The software is provided "as is", without warranty of any kind, express or
implied, including but not limited to the warranties of merchantability, fitness
for a particular purpose and non-infringement. To the maximum extent permitted by
law, the authors are not liable for any claim, damages or other liability arising
from the use of the software.

## Changes

Material changes to what the application does are disclosed in the repository's
commit history and in the version sections of `README.md`.

Contact: gzmn@vip.qq.com
