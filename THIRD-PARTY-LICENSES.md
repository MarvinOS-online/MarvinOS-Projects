# Third-party licenses

MarvinOS Projects contains no third-party code, fonts, icons, or other
bundled assets. Everything in this repository and in the `marvinos-projects`
package was written for MarvinOS and is licensed under the GNU Affero
General Public License v3 (see `LICENSE`).

## Runtime dependencies

These are separate Debian packages. They are used at run time and are not
copied into this package. Their license texts are installed under
`/usr/share/doc/<package>/copyright`.

| Component | Debian package | License | Needed for |
|---|---|---|---|
| Python | `python3` | PSF-2.0 | Everything |
| SQLite | `libsqlite3-0` (through Python) | Public domain | Run state |
| systemd | `systemd` | LGPL-2.1-or-later | Starting the service |
| PyGObject | `python3-gi` | LGPL-2.1-or-later | Desktop window |
| GTK | `gir1.2-gtk-3.0` or `gir1.2-gtk-4.0` | LGPL-2.1-or-later | Desktop window |
| WebKitGTK | `gir1.2-webkit2-4.1` or `gir1.2-webkit-6.0` | LGPL-2.1-or-later, BSD-2-Clause | Desktop window |
| libsoup | `gir1.2-soup-3.0` | LGPL-2.0-or-later | Desktop window |
| GLib (`gio`) | `libglib2.0-bin` | LGPL-2.1-or-later | Opening folders |
| libnotify | `libnotify-bin` | LGPL-2.1-or-later | Notifications |

## Development only

`devfake/office_actions.json` is a copy of the action descriptions published
by MarvinOS Office, which is also AGPLv3. It is used by tests and is not
packaged.
