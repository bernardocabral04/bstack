#!/bin/sh
# Run Swift and both Python suites. Reject undiscoverable test folders.

set -u
cd "$(dirname "$0")/.." || exit 1

failed=0

echo "== swift test"
swift test || failed=1

for folder in plugins/cpa-management/test scripts/tests; do
    if [ ! -d "$folder" ] || [ -z "$(find "$folder" -type f -name 'test*.py' -print -quit)" ]; then
        echo "== $folder: no Python tests yet"
        continue
    fi

    # O `unittest` só desce a subpastas que sejam pacotes. Um `test*.py` numa
    # subpasta sem `__init__.py` ficaria por correr sem ninguém dar por isso.
    hidden=$(find "$folder" -mindepth 1 -type d ! -name '__pycache__' | while IFS= read -r subfolder; do
        [ -n "$(find "$subfolder" -type f -name 'test*.py' -print -quit)" ] || continue
        [ -f "$subfolder/__init__.py" ] || echo "$subfolder"
    done)
    if [ -n "$hidden" ]; then
        echo "== $folder: unittest cannot reach the tests under these folders (no __init__.py):"
        echo "$hidden"
        failed=1
        continue
    fi

    echo "== python3 -m unittest ($folder)"
    python3 -m unittest discover --start-directory "$folder" --pattern 'test*.py'
    status=$?
    if [ "$status" -eq 5 ]; then
        echo "== $folder: has test files but no test ran"
    fi
    [ "$status" -eq 0 ] || failed=1
done

if [ "$failed" -ne 0 ]; then
    echo "== Tests failed"
    exit 1
fi
echo "== All tests passed"
