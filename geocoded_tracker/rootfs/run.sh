#!/command/with-contenv sh
set -eu

python3 /install_companion.py
exec python3 /app.py
