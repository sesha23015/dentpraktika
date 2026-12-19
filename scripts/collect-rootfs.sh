#!/bin/sh
# Сборка staging-директорий rootfs-py / rootfs-nginx для безбазовых образов (FROM scratch).
# Окружение офлайн: образы docker.io недоступны, поэтому runtime-бинарники и библиотеки
# копируются с хоста (тот же ядро/архитектура, стенд только для теста).
set -eu

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY_PREFIX=/home/kirill/.pyenv/versions/3.12.12
BACKEND="$ROOT/backend"
NGINX="$ROOT/nginx"

STAGE_PY="$ROOT/rootfs-py"
STAGE_NGINX="$ROOT/rootfs-nginx"

rm -rf "$STAGE_PY" "$STAGE_NGINX"
mkdir -p "$STAGE_PY$PY_PREFIX/bin" "$STAGE_PY$PY_PREFIX/lib" "$STAGE_PY/app" \
         "$STAGE_PY/usr/lib/x86_64-linux-gnu" "$STAGE_PY/lib/x86_64-linux-gnu" "$STAGE_PY/lib64" \
         "$STAGE_NGINX/usr/sbin" "$STAGE_NGINX/etc/nginx" "$STAGE_NGINX/usr/share/nginx/html" \
         "$STAGE_NGINX/etc/nginx/tls" "$STAGE_NGINX/lib/x86_64-linux-gnu" \
         "$STAGE_NGINX/lib64" "$STAGE_NGINX/tmp/nginx/body" "$STAGE_NGINX/etc"

# --- Python runtime -------------------------------------------------------
cp -L "$PY_PREFIX/bin/python3" "$STAGE_PY$PY_PREFIX/bin/python3"
cp -L "$PY_PREFIX/lib/libpython3.12.so.1.0" "$STAGE_PY$PY_PREFIX/lib/libpython3.12.so.1.0"
cp -L "$PY_PREFIX/lib/libpython3.12.so" "$STAGE_PY$PY_PREFIX/lib/libpython3.12.so" 2>/dev/null || true
cp -L "$PY_PREFIX/lib/libpython3.so" "$STAGE_PY$PY_PREFIX/lib/libpython3.so" 2>/dev/null || true
# Стандартная библиотека Python.
cp -rL "$PY_PREFIX/lib/python3.12" "$STAGE_PY$PY_PREFIX/lib/python3.12"
# Зависимости приложения из тестового venv (без __pycache__).
cp -rL "$BACKEND/.venv/lib/python3.12/site-packages" "$STAGE_PY$PY_PREFIX/lib/python3.12/site-packages"
chmod -R u+w "$STAGE_PY$PY_PREFIX/lib/python3.12/site-packages"
find "$STAGE_PY$PY_PREFIX/lib/python3.12/site-packages" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true
# Исходники приложения, миграции и конфигурация Alembic.
cp -r "$BACKEND/dentcourse" "$BACKEND/migrations" "$BACKEND/alembic.ini" "$BACKEND/docker-entrypoint.py" "$STAGE_PY/app/"
chmod +x "$STAGE_PY/app/docker-entrypoint.py"

# --- Общие библиотеки Python / psycopg / расширений -----------------------
copy_lib() {
    # copy_lib <src> : копирует реальный файл (разыменовывая симлинк) под тем же именем.
    src="$1"; dst="$2"
    mkdir -p "$(dirname "$dst")"
    cp -L "$src" "$dst"
}

for lib in \
    $PY_PREFIX/lib/libpython3.12.so.1.0 \
    /lib/x86_64-linux-gnu/libc.so.6 \
    /lib/x86_64-linux-gnu/libm.so.6 \
    /lib/x86_64-linux-gnu/libpthread.so.0 \
    /lib/x86_64-linux-gnu/librt.so.1 \
    /lib/x86_64-linux-gnu/libdl.so.2 \
    /lib/x86_64-linux-gnu/libgcc_s.so.1 \
    /usr/lib/x86_64-linux-gnu/libpq.so.5.18 \
    /lib/x86_64-linux-gnu/libssl.so.3 \
    /lib/x86_64-linux-gnu/libcrypto.so.3 \
    /lib/x86_64-linux-gnu/libz.so.1 \
    /lib/x86_64-linux-gnu/libgssapi_krb5.so.2 \
    /lib/x86_64-linux-gnu/libldap.so.2 \
    /lib/x86_64-linux-gnu/libkrb5.so.3 \
    /lib/x86_64-linux-gnu/libk5crypto.so.3 \
    /lib/x86_64-linux-gnu/libcom_err.so.2 \
    /lib/x86_64-linux-gnu/libkrb5support.so.0 \
    /lib/x86_64-linux-gnu/liblber.so.2 \
    /lib/x86_64-linux-gnu/libsasl2.so.2 \
    /lib/x86_64-linux-gnu/libgnutls.so.30 \
    /lib/x86_64-linux-gnu/libkeyutils.so.1 \
    /lib/x86_64-linux-gnu/libresolv.so.2 \
    /lib/x86_64-linux-gnu/libp11-kit.so.0 \
    /lib/x86_64-linux-gnu/libidn2.so.0 \
    /lib/x86_64-linux-gnu/libunistring.so.5 \
    /lib/x86_64-linux-gnu/libtasn1.so.6 \
    /lib/x86_64-linux-gnu/libnettle.so.8 \
    /lib/x86_64-linux-gnu/libhogweed.so.6 \
    /lib/x86_64-linux-gnu/libgmp.so.10 \
    /lib/x86_64-linux-gnu/libffi.so.8 \
; do
    [ -e "$lib" ] || { echo "missing library: $lib" >&2; exit 1; }
    copy_lib "$lib" "$STAGE_PY$lib"
done
# Динамический линковщик и альтернативные имена SONAME.
copy_lib /lib64/ld-linux-x86-64.so.2 "$STAGE_PY/lib64/ld-linux-x86-64.so.2"
copy_lib /lib64/ld-linux-x86-64.so.2 "$STAGE_PY/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"
cp -L "$PY_PREFIX/lib/libpython3.12.so.1.0" "$STAGE_PY$PY_PREFIX/lib/libpython3.12.so.1"
# Часовые пояса для zoneinfo.
mkdir -p "$STAGE_PY/usr/share"
cp -rL /usr/share/zoneinfo "$STAGE_PY/usr/share/zoneinfo"

# --- Nginx runtime --------------------------------------------------------
cp -L /usr/sbin/nginx "$STAGE_NGINX/usr/sbin/nginx"
for lib in \
    /lib/x86_64-linux-gnu/libcrypt.so.1 \
    /lib/x86_64-linux-gnu/libcrypt.so.1.1.0 \
    /lib/x86_64-linux-gnu/libpcre2-8.so.0 \
    /lib/x86_64-linux-gnu/libpcre2-8.so.0.11.2 \
    /lib/x86_64-linux-gnu/libssl.so.3 \
    /lib/x86_64-linux-gnu/libcrypto.so.3 \
    /lib/x86_64-linux-gnu/libz.so.1 \
    /lib/x86_64-linux-gnu/libz.so.1.3 \
    /lib/x86_64-linux-gnu/libc.so.6 \
    /lib64/ld-linux-x86-64.so.2 \
; do
    [ -e "$lib" ] || { echo "missing library: $lib" >&2; exit 1; }
    case "$lib" in
        /lib64/*) copy_lib "$lib" "$STAGE_NGINX$lib" ; copy_lib "$lib" "$STAGE_NGINX/lib/x86_64-linux-gnu/$(basename "$lib")" ;;
        /lib/*)   copy_lib "$lib" "$STAGE_NGINX$lib" ;;
    esac
done
cp -L /etc/nginx/mime.types "$STAGE_NGINX/etc/nginx/mime.types"
cp "$NGINX/nginx.conf" "$STAGE_NGINX/etc/nginx/nginx.conf"
cp "$NGINX/htdocs/index.html" "$STAGE_NGINX/usr/share/nginx/html/index.html"
cp "$NGINX/tls/cert.pem" "$STAGE_NGINX/etc/nginx/tls/cert.pem"
cp "$NGINX/tls/key.pem" "$STAGE_NGINX/etc/nginx/tls/key.pem"
chmod 600 "$STAGE_NGINX/etc/nginx/tls/key.pem"
# Минимальные записи для getpwnam/getgrnam (nginx user root).
cat > "$STAGE_NGINX/etc/passwd" <<'EOF'
root:x:0:0:root:/root:/usr/sbin/nologin
EOF
cat > "$STAGE_NGINX/etc/group" <<'EOF'
root:x:0:
EOF

echo "rootfs-py: $STAGE_PY"
echo "rootfs-nginx: $STAGE_NGINX"
