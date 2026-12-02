#!/bin/sh
# Run on the release builder. The evaluation host consumes the finished files.
set -eu
release_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
output=${1:-"$release_dir/../dist/mailhub-runtime.tar.gz"}
source_repo=${2:-https://github.com/Task-Web/mailhub_web.git}
revision=6ea8fb2e8071a53a2d23c39bd206e848957f0f67
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git init -q "$work/source"
git -C "$work/source" fetch -q --depth 1 "$source_repo" "$revision"
git -C "$work/source" checkout -q --detach FETCH_HEAD
git -C "$work/source" apply "$release_dir/mailhub-identity.patch"
(
    cd "$work/source/frontend"
    npm ci --no-audit --no-fund
    VITE_API_BASE=/api npm run build
)
runtime="$work/release/mailhub-runtime"
mkdir -p "$runtime/wheels"
cp -R "$work/source/frontend/dist" "$runtime/frontend"
cp -R "$work/source/backend/app" "$runtime/app"
printf '%s\n' "$revision" > "$runtime/SOURCE_REVISION"
uv export --project "$work/source/backend" --frozen --no-dev --no-emit-project \
    --no-header --no-annotate --output-file "$runtime/requirements.txt" >/dev/null
download_wheels() {
    uv run --no-project --python 3.12 --with pip==26.1.1 python -m pip download \
        --disable-pip-version-check --only-binary=:all: --require-hashes --no-deps \
        --dest "$runtime/wheels" -r "$runtime/requirements.txt" "$@"
}
download_wheels --platform manylinux_2_28_x86_64 --platform manylinux_2_27_x86_64 \
    --platform manylinux_2_24_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux2014_x86_64
download_wheels --platform macosx_12_0_arm64 --platform macosx_11_0_arm64
mkdir -p "$(dirname -- "$output")"
COPYFILE_DISABLE=1 tar -czf "$work/mailhub-runtime.tar.gz" -C "$work" release/mailhub-runtime
mv "$work/mailhub-runtime.tar.gz" "$output"
