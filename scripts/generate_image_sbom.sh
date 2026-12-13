#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
platform=${FININTEL_BUILD_PLATFORM:-linux/arm64}
tag_suffix=$(printf '%s' "$platform" | tr '/' '-')
output_dir="$repo_root/docs/development/supply-chain/reports/image-sboms"

mkdir -p "$output_dir"

for image in backend collector web maintenance
do
  tag="finintel-${image}:${tag_suffix}"
  docker scout sbom \
    --platform "$platform" \
    --format cyclonedx \
    --output "$output_dir/${image}-${tag_suffix}.cdx.json" \
    "local://${tag}"
done

echo "PASS: image CycloneDX SBOMs generated for $platform"
