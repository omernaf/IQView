import subprocess
import os
import sys
from pathlib import Path

def run_command(cmd, cwd=None):
    """Utility to run a command and print output."""
    print(f"\n> {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=cwd)
    if result.returncode != 0:
        print(f"Error: Command failed with exit code {result.returncode}")
        sys.exit(result.returncode)

def main():
    import argparse
    parser = argparse.ArgumentParser(description="Build IQView Project")
    parser.add_argument("--offline-wheels", type=str, default=None,
                        help="Path to directory containing pre-downloaded offline wheels (e.g. offline_dist/linux/py312)")
    args = parser.parse_args()

    scripts_dir = Path(__file__).resolve().parent
    repo_root = scripts_dir.parent
    offline_wheels = (
        str(Path(args.offline_wheels).resolve()) if args.offline_wheels else None
    )

    # Always build the wheel/sdist
    print("Step 1: Building Python wheel and sdist...")
    run_command([sys.executable, "-m", "build"], cwd=repo_root)

    # Build the Debian package
    print("\nStep 2: Building Debian package (.deb)...")
    cmd = [sys.executable, str(scripts_dir / "make_deb.py")]
    if offline_wheels:
        cmd.extend(["--offline-wheels", offline_wheels])
    run_command(cmd, cwd=repo_root)
    
    print("\nBuild complete! Check the 'dist/' directory for output.")

if __name__ == "__main__":
    main()
