# Образ сервиса ДентКурс (без интернет-сборки: офлайн-стенд).
# runtime-библиотеки и стандартная библиотека Python копируются со хоста в staging-директорию
# скриптом ../scripts/collect-rootfs.sh; образ собирается без базового образа (FROM scratch).
FROM scratch

COPY rootfs-py/ /

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    LD_LIBRARY_PATH=/home/kirill/.pyenv/versions/3.12.12/lib:/lib/x86_64-linux-gnu:/usr/lib/x86_64-linux-gnu

EXPOSE 8000

ENTRYPOINT ["/home/kirill/.pyenv/versions/3.12.12/bin/python3", "/app/docker-entrypoint.py"]
