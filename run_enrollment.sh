#!/bin/bash
cd "$(dirname "$0")"
source prepare_env.sh
echo "Starting iClassPro enrollment at $(date)"
python3 iclasspro.py "$@"
status=$?

echo "Enrollment completed at $(date)"
exit "$status"
