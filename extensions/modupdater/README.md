# Extension "ModUpdater"
Keeps aircraft mods of a DCS server on the latest GitHub release. New versions are installed at the next server start.

## How it works
1. While the server runs, the extension looks for new releases, downloads the zip, checks it and unpacks it next to your
   mods. DCS doesn't see any of this.
2. At the next start of the server, before DCS is launched, it swaps the folders. This takes less than a second.
3. If anything goes wrong, the old version stays, the server starts as usual and your admins get a message in Discord.

A release is only used if the zip is complete (size, SHA256 if GitHub has one, and the checksum of every file) and the
version in the mod's `entry.lua` matches the release. This finds damaged files. It can't find bugs in a mod.

Only what is listed in `paths` is ever changed. Anything else in a zip is ignored, and the mod can be packed as
`Mods/aircraft/<name>`, as `<name>`, or as either of them inside another folder.

## Configuration
```yaml
# config/nodes.yaml
MyNode:
  # [...]
  instances:
    DCS.dcs_serverrelease:
      # [...]
      extensions:
        ModUpdater:
          enabled: true
          minutes: 60               # optional: time between two checks (default: 60, minimum: 5)
          cache: '%USERPROFILE%\Documents\ModUpdater'   # optional: where the zips are kept (default)
          keep: 2                   # optional: number of zips kept per mod (default: 2)
          mods:
            AH-6L:
              repo: NettoZer0/AH-6L
            F111F:
              repo: my-organization/F111F-releases
              asset: '^F-111F_.*[.]zip$'
              paths:
                - Mods/aircraft/F111F
                - Scripts/Hooks/F111F_hook.lua
              delay_hours: 48
```

| Option        | Meaning                                                                                                     |
|---------------|-------------------------------------------------------------------------------------------------------------|
| `repo`        | The GitHub repository with the releases.                                                                    |
| `private`     | Set it to `true` for a private repository, see below. Default: `false`.                                     |
| `asset`       | Regular expression that matches exactly one file of each release. Default: any `.zip`.                      |
| `paths`       | What the mod owns in Saved Games, the aircraft folder first. Default: `Mods/aircraft/<name>`. Allowed are single items below `Mods/aircraft`, `Mods/tech`, `Mods/Services` and `Scripts/Hooks`. |
| `version`     | Stay on this version, for example `"0.4.0"`. Always use quotes, otherwise YAML reads `1.40` as `1.4`.        |
| `delay_hours` | Only use a release that is at least this old. Default: 0.                                                   |
| `enabled`     | Set it to `false` to stop updating a single mod. The mod stays installed.                                   |

Restart DCSServerBot after changing the configuration.

> [!IMPORTANT]
> Mods can contain DLLs and scripts that run on your server. Only add repositories you trust.

> [!NOTE]
> Don't manage the same mod with the ModManager service.

## Private repositories
DCSServerBot needs a GitHub token to read a private repository:
1. In GitHub, create a fine-grained personal access token. The owner has to be the account the repository belongs to.
   Select only the repositories you need and give it one permission: `Contents`, read-only.
2. Store it on each node that uses the mod. Run this in the DCSServerBot folder with the bot's Python; it asks for the
   token without showing it:
   ```
   python -c "import getpass; from core.utils.os import set_password; set_password('modupdater_github', getpass.getpass('Token: '))"
   ```
3. Set `private: true` for the mod.

There is one token per node. It is only sent for mods marked as `private`. Never put it in `nodes.yaml`. When it expires,
your admins get a message in Discord; store a new one the same way. No restart is needed.

> [!NOTE]
> Your players can't download from a private repository. Make sure they get the same version another way.

## Going back to an older version
Set `version` to the version you want, restart DCSServerBot and wait for the message that it is ready. Then restart the
DCS server. Without `version`, the extension never installs an older version than the one you have.

The version that was replaced last is also kept in `Saved Games\<instance>\ModUpdater\previous`. You can copy it back by
hand while DCS is down.

## Good to know
- A mod that you copied in by hand is taken over. If it is already up to date, nothing changes.
- Files you changed inside a mod's folder are replaced by an update.
- An update makes a mod available to the server, not to a mission. The aircraft has to be in your mission, too.
- Your players need the same version. The installed versions are shown in the server status embed.
- Disabling the extension stops the updates. It doesn't remove any mod.
