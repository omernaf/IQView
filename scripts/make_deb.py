import os
import sys
import tarfile
import io
import time
import shutil
import subprocess
from pathlib import Path

# Metadata
PACKAGE_NAME = "iqview"
MAINTAINER = "Omer Naftali <omernaftali1@gmail.com>"
DESCRIPTION = "High-performance Static RF Spectrogram Viewer"
SECTION = "science"
PRIORITY = "optional"
ARCHITECTURE = "amd64"

def create_ar_archive(output_path, files):
    """
    Creates a basic 'ar' archive (the format of a .deb file).
    files: list of (filename, bytes)
    """
    out_p = Path(output_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    with open(out_p, 'wb') as f:
        # Global header
        f.write(b"!<arch>\n")
        
        for name, data in files:
            # File header
            # name (16), timestamp (12), owner (6), group (6), mode (8), size (10), marker (2)
            timestamp = str(int(time.time())).ljust(12)
            owner = "0".ljust(6)
            group = "0".ljust(6)
            mode = "100644".ljust(8)
            size = str(len(data)).ljust(10)
            
            header = f"{name.ljust(16)}{timestamp}{owner}{group}{mode}{size}\x60\n"
            f.write(header.encode('ascii'))
            f.write(data)
            
            # Pad to even byte boundary
            if len(data) % 2 != 0:
                f.write(b"\n")

def get_project_version():
    """Extract version from pyproject.toml."""
    try:
        with open("pyproject.toml", "r") as f:
            for line in f:
                if line.strip().startswith("version ="):
                    return line.split("=")[1].strip().strip('"').strip("'")
    except Exception:
        pass
    return "0.8.0"

def find_wheel():
    """Find the .whl in dist/. Only needed for offline builds."""
    dist_dir = Path("dist")
    if not dist_dir.exists():
        return None
    wheels = list(dist_dir.glob("iqview-*.whl"))
    if not wheels:
        return None
    # Return the latest one
    return sorted(wheels)[-1]

def make_deb(offline_wheels=None):
    version = get_project_version()

    # For offline builds we still need a local wheel to bundle
    if offline_wheels:
        wheel_path = find_wheel()
        if not wheel_path:
            print("Error: No .whl found in dist/. Run 'python -m build' first for offline builds.")
            sys.exit(1)

    suffix = "_offline" if offline_wheels else ""
    print(f"Building .deb for IQView v{version}{suffix}...")

    # 1. Create Control Tarball
    control_buf = io.BytesIO()
    # Force GNU_FORMAT to avoid 'PAX tar header' errors on some Linux distros
    with tarfile.open(fileobj=control_buf, mode='w:gz', format=tarfile.GNU_FORMAT) as tar:
        # control file
        control_content = f"""Package: {PACKAGE_NAME}
Version: {version}
Section: {SECTION}
Priority: {PRIORITY}
Architecture: {ARCHITECTURE}
Maintainer: {MAINTAINER}
Description: {DESCRIPTION}
Depends: python3, python3-pip, python3-venv, libgl1, libxcb-cursor0
"""
        control_bytes = control_content.encode('utf-8')
        c_info = tarfile.TarInfo("control")
        c_info.size = len(control_bytes)
        c_info.mtime = time.time()
        tar.addfile(c_info, io.BytesIO(control_bytes))
        
        # postinst script
        if offline_wheels:
            # Offline: install from the bundled local wheels (no internet required)
            postinst_content = f"""#!/bin/bash
set -e

APP_DIR="/opt/iqview"
VENV_DIR="$APP_DIR/venv"
WHEEL_PATH="$APP_DIR/{wheel_path.name}"

echo "Setting up IQView virtual environment in $VENV_DIR..."
mkdir -p "$APP_DIR"
python3 -m venv "$VENV_DIR"

echo "Installing IQView and dependencies from local wheels..."
"$VENV_DIR/bin/pip" install --no-index --find-links="$APP_DIR/wheels" "$WHEEL_PATH"

echo "Creating launcher script..."
cat << 'EOF' > /usr/bin/iqview
#!/bin/bash
# Disable system platform theme integration to prevent Qt library collisions
export QT_QPA_PLATFORMTHEME=""
export QT_STYLE_OVERRIDE=""
exec "/opt/iqview/venv/bin/iqview" "$@"
EOF
chmod +x /usr/bin/iqview

# Remove any legacy /usr/local/bin/iqview symlink that would shadow /usr/bin/iqview
if [ -L /usr/local/bin/iqview ]; then
    LINK_TARGET=$(readlink /usr/local/bin/iqview || true)
    case "$LINK_TARGET" in
        /opt/iqview/*) rm -f /usr/local/bin/iqview ;;
    esac
fi

# Trigger desktop integration to set up associations
echo "Configuring desktop integration and file associations..."
IQVIEW_LAUNCHER_PATH="/usr/bin/iqview" /usr/bin/iqview --install-desktop

echo "IQView installation complete."
exit 0
"""
        else:
            # Online: create venv and install iqview from the user's configured PyPI
            postinst_content = f"""#!/bin/bash
set -e

APP_DIR="/opt/iqview"
VENV_DIR="$APP_DIR/venv"

echo "Setting up IQView virtual environment in $VENV_DIR..."
mkdir -p "$APP_DIR"
python3 -m venv "$VENV_DIR"

# -- Locate the invoking user's pip configuration ---------------------
# On private networks the pip.conf with the internal PyPI index-url
# lives in the *invoking user's* home, not root's.  When the package is
# installed via `sudo dpkg -i`, sudo sets SUDO_USER to the real user
# who ran the command.  We use `getent passwd` to reliably resolve that
# user's home directory (we never rely on $HOME which dpkg may reset).
#
# Search order (first found wins):
#   1. Invoking user's ~/.config/pip/pip.conf   (XDG standard)
#   2. Invoking user's ~/.pip/pip.conf          (legacy location)
#   3. Root's          ~/.config/pip/pip.conf
#   4. Root's          ~/.pip/pip.conf
#   5. System-wide     /etc/pip.conf
#
# The found file is copied into $VENV_DIR/pip.conf which pip reads as
# the "site-level" configuration for the virtual environment.
PIP_CONF_FOUND=""

# Build the candidate list
CANDIDATES=""

# 1-2: Invoking user's config (only if SUDO_USER is set and isn't root)
if [ -n "$SUDO_USER" ] && [ "$SUDO_USER" != "root" ]; then
    INVOKER_HOME=$(getent passwd "$SUDO_USER" | cut -d: -f6)
    if [ -n "$INVOKER_HOME" ]; then
        CANDIDATES="$INVOKER_HOME/.config/pip/pip.conf $INVOKER_HOME/.pip/pip.conf"
    fi
fi

# 3-4: Root's config
CANDIDATES="$CANDIDATES /root/.config/pip/pip.conf /root/.pip/pip.conf"

# 5: System-wide
CANDIDATES="$CANDIDATES /etc/pip.conf"

for pip_conf in $CANDIDATES; do
    if [ -f "$pip_conf" ]; then
        cp "$pip_conf" "$VENV_DIR/pip.conf"
        echo "Copied pip configuration from $pip_conf into venv"
        PIP_CONF_FOUND="$pip_conf"
        break
    fi
done

if [ -z "$PIP_CONF_FOUND" ]; then
    echo "No pip configuration found; using default PyPI index."
fi

echo "Installing latest IQView from PyPI..."
"$VENV_DIR/bin/pip" install --upgrade iqview

echo "Creating launcher script..."
cat << 'EOF' > /usr/bin/iqview
#!/bin/bash
# Disable system platform theme integration to prevent Qt library collisions
export QT_QPA_PLATFORMTHEME=""
export QT_STYLE_OVERRIDE=""
exec "/opt/iqview/venv/bin/iqview" "$@"
EOF
chmod +x /usr/bin/iqview

# Remove any legacy /usr/local/bin/iqview symlink that would shadow /usr/bin/iqview
if [ -L /usr/local/bin/iqview ]; then
    LINK_TARGET=$(readlink /usr/local/bin/iqview || true)
    case "$LINK_TARGET" in
        /opt/iqview/*) rm -f /usr/local/bin/iqview ;;
    esac
fi

# Trigger desktop integration to set up associations
echo "Configuring desktop integration and file associations..."
IQVIEW_LAUNCHER_PATH="/usr/bin/iqview" /usr/bin/iqview --install-desktop

echo "IQView installation complete."
exit 0
"""

        postinst_bytes = postinst_content.encode('utf-8')
        p_info = tarfile.TarInfo("postinst")
        p_info.size = len(postinst_bytes)
        p_info.mtime = time.time()
        p_info.mode = 0o755
        tar.addfile(p_info, io.BytesIO(postinst_bytes))
        
        # prerm script
        prerm_content = f"""#!/bin/bash
set -e

case "$1" in
    remove|purge)
        # Run uninstall-desktop before removing the files
        if [ -f /usr/bin/iqview ]; then
            /usr/bin/iqview --uninstall-desktop || true
            rm -f /usr/bin/iqview
        fi

        echo "Removing IQView files..."
        rm -rf /opt/iqview
        ;;
    upgrade|failed-upgrade|deconfigure)
        # Preserve /opt/iqview and /usr/bin/iqview during upgrades so dpkg rollback stays intact
        ;;
esac

exit 0
"""
        prerm_bytes = prerm_content.encode('utf-8')
        pr_info = tarfile.TarInfo("prerm")
        pr_info.size = len(prerm_bytes)
        pr_info.mtime = time.time()
        pr_info.mode = 0o755
        tar.addfile(pr_info, io.BytesIO(prerm_bytes))

    # 2. Create Data Tarball
    data_buf = io.BytesIO()
    with tarfile.open(fileobj=data_buf, mode='w:gz', format=tarfile.GNU_FORMAT) as tar:
        # Explicitly add directories. dpkg needs these entries to create parent folders.
        dirs_to_add = ["opt/", "opt/iqview/"]
        if offline_wheels:
            dirs_to_add.append("opt/iqview/wheels/")
            
        for d in dirs_to_add:
            d_info = tarfile.TarInfo(d)
            d_info.type = tarfile.DIRTYPE
            d_info.mtime = int(time.time())
            d_info.mode = 0o755
            tar.addfile(d_info)

        if offline_wheels:
            # Bundle the iqview wheel itself
            tar.add(wheel_path, arcname=f"opt/iqview/{wheel_path.name}")

            # Bundle dependency wheels
            offline_path = Path(offline_wheels)
            if not offline_path.exists() or not offline_path.is_dir():
                print(f"Error: Offline wheels directory '{offline_wheels}' does not exist.")
                sys.exit(1)
                
            print(f"Packaging offline wheels from '{offline_wheels}'...")
            for w in offline_path.glob("*.whl"):
                if w.name.startswith("iqview-"):
                    # Avoid duplicate packaging of iqview wheel
                    continue
                tar.add(w, arcname=f"opt/iqview/wheels/{w.name}")

        # Online build: data tarball only contains the /opt/iqview/ directory skeleton.
        # pip install will populate the venv at install time.

    # 3. Create the .deb
    dist_dir = Path("dist")
    dist_dir.mkdir(parents=True, exist_ok=True)
    output_filename = str(dist_dir / f"{PACKAGE_NAME}_{version}{suffix}_{ARCHITECTURE}.deb")
    create_ar_archive(output_filename, [
        ("debian-binary", b"2.0\n"),
        ("control.tar.gz", control_buf.getvalue()),
        ("data.tar.gz", data_buf.getvalue())
    ])
    
    print(f"Successfully created {output_filename}")

def main():
    import argparse
    parser = argparse.ArgumentParser(description="Build IQView Debian Package")
    parser.add_argument("--offline-wheels", type=str, default=None,
                        help="Path to directory containing pre-downloaded offline wheels (e.g. offline_dist/linux/py312)")
    args = parser.parse_args()
    make_deb(offline_wheels=args.offline_wheels)

if __name__ == "__main__":
    main()
