#!/usr/bin/env bash
# Build marvinos-projects as a local .deb. Needs no network and no root.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${HERE}/../.." && pwd)"
PKG="marvinos-projects"
VERSION="${MARVINOS_PROJECTS_VERSION:-$(date +%Y.%m.%d.%H%M)}"
OUT="${MARVINOS_PROJECTS_OUT:-${ROOT}/dist}"
mkdir -p "${OUT}"
STAGE="$(mktemp -d "${OUT}/.stage.XXXXXX")"
trap 'rm -rf "${STAGE}"' EXIT
umask 022

LIB="${STAGE}/usr/lib/${PKG}"
DOC="${STAGE}/usr/share/doc/${PKG}"
UNITS="${STAGE}/usr/lib/systemd/user"
mkdir -p "${LIB}" "${DOC}" "${UNITS}" "${STAGE}/DEBIAN"

# copy <source dir> <target dir>: only source and data, never caches.
copy() {
  (cd "$1" && find . -type f \( -name '*.py' -o -name '*.json' -o -name '*.html' -o -name '*.js' \
      -o -name '*.css' -o -name '*.svg' \) -print0 | while IFS= read -r -d '' f; do
    install -D -m 0644 "$f" "$2/$f"
  done)
}
copy "${ROOT}/src/marvinos_projects" "${LIB}/marvinos_projects"
copy "${ROOT}/ui" "${LIB}/ui"
install -D -m 0755 "${HERE}/marvinos-projects" "${STAGE}/usr/bin/marvinos-projects"

install -m 0644 "${HERE}/marvinos-projects.socket" "${HERE}/marvinos-projects.service" \
  "${HERE}/marvinos-projects-resume.service" "${UNITS}/"
# Static links enable the units for every user without maintainer scripts.
mkdir -p "${UNITS}/sockets.target.wants" "${UNITS}/default.target.wants"
ln -s ../marvinos-projects.socket "${UNITS}/sockets.target.wants/marvinos-projects.socket"
ln -s ../marvinos-projects-resume.service "${UNITS}/default.target.wants/marvinos-projects-resume.service"

install -D -m 0644 "${HERE}/com.marvinos.Projects.desktop" \
  "${STAGE}/usr/share/applications/com.marvinos.Projects.desktop"
install -D -m 0644 "${HERE}/marvinos-projects.svg" \
  "${STAGE}/usr/share/icons/hicolor/scalable/apps/marvinos-projects.svg"

install -m 0644 "${ROOT}/LICENSE" "${ROOT}/AS-IS.txt" "${ROOT}/THIRD-PARTY-LICENSES.md" \
  "${ROOT}/README.md" "${DOC}/"
install -m 0644 "${ROOT}/LICENSE" "${DOC}/copyright"
for f in user-guide.md workflows.md api.md file-api-projects.md security.md; do
  sed "s#\.\./src/marvinos_projects/data/##" "${ROOT}/docs/${f}" > "${DOC}/${f}"
done
install -m 0644 "${ROOT}/src/marvinos_projects/data/workflow.schema.json" "${DOC}/"

# The package has no maintainer scripts, so installing, upgrading, and
# removing it never touch a user's projects or state.
cat > "${STAGE}/DEBIAN/control" <<CONTROL
Package: ${PKG}
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: all
Maintainer: MarvinOS <https://github.com/MarvinOS-online>
Homepage: https://github.com/MarvinOS-online/MarvinOS-Projects
Installed-Size: $(du -sk "${STAGE}/usr" | awk '{print $1}')
Depends: marvinos-desktop, python3 (>= 3.11), systemd
Recommends: python3-gi, gir1.2-webkit2-4.1 | gir1.2-webkit-6.0, gir1.2-soup-3.0, libnotify-bin, libglib2.0-bin
Description: MarvinOS projects and workflows
 Keeps the files of each project in one folder, lets Chat and other MarvinOS
 tools work inside the active project, and runs saved workflows. Each user
 gets a private service on a Unix socket.
CONTROL

find "${STAGE}" -type d -exec chmod 0755 {} +
DEB="${OUT}/${PKG}_${VERSION}_all.deb"
dpkg-deb --root-owner-group -Zxz --build "${STAGE}" "${DEB}"
echo "built ${DEB}"
