# Образ nginx для офлайн-стенда (FROM scratch): бинарник и библиотеки копируются со хоста
# скриптом ../scripts/collect-rootfs.sh. Контейнер служит только HTTPS на 443.
FROM scratch

COPY rootfs-nginx/ /

EXPOSE 443

CMD ["/usr/sbin/nginx", "-g", "daemon off;"]
