# IONOS IP Updater

Actualiza los dominios de DynDNS de IONOS al detectar un cambio en la IP pública. El contenedor realiza una comprobación al arrancar y después cada cinco minutos; no necesita cron en el equipo anfitrión.

## Configuración

1. Copia `docker-compose.yml` al equipo donde quieras desplegarlo.
2. Sustituye `IONOS_USER`, `IONOS_PASS` y `IONOS_DOMAINS` por tus valores en la sección `environment`.
3. Descarga desde GitHub Container Registry y arranca el servicio:

   ```sh
   docker compose pull
   docker compose up -d
   ```

Compose usa la imagen publicada como `ghcr.io/acallejp97/ionos-ip-updater:latest`. La zona horaria predeterminada es `Europe/Madrid`; puedes cambiar `TZ` en `docker-compose.yml` por otra zona IANA, por ejemplo `Europe/London` o `UTC`. El intervalo predeterminado es de 300 segundos y la pausa entre dominios es de 60 segundos; puedes cambiar `UPDATE_INTERVAL_SECONDS` y `DOMAIN_DELAY_SECONDS` directamente en el YAML. El volumen Docker `ip-cache` conserva el último IP y las URLs privadas de actualización DynDNS, necesarias para cambiar los registros sin volver a activar la configuración en cada ciclo.

Si una configuración DynDNS existente no tiene una URL guardada y la API de IONOS solo devuelve un `bulkId`, el servicio lo informa como error en lugar de dar la actualización por válida. Reactiva esa configuración en IONOS para obtener una URL nueva; el servicio la guardará en el volumen para los siguientes reinicios.

Consulta la salida con:

```sh
docker compose logs -f
```

El YAML contiene placeholders de ejemplo: sustitúyelos antes de arrancar y no publiques tus credenciales reales. Si las credenciales se han guardado o compartido previamente en texto plano, revócalas y genera unas nuevas en IONOS antes de desplegar.
