# Install test

Builds a clean container, runs `./install` (plain, then `--with-sidecar`) as a non-root user, and checks that every link and rendered agent landed where expected and that Codeflow was checked out at the pinned commit and runs from its source folder. A failing check fails the build.

Run from the repo root: `docker build -f tests/install/Dockerfile --progress=plain .`
