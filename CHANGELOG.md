# Historial de cambios

## 1.1.0 · sin publicar
- **Nuevo:** `netbox_sync.py`, sincronización con NetBox en los dos sentidos: genera el inventario de NetKit desde NetBox (`exportar`) y vuelca en NetBox el número de serie, la versión y la fecha de la última copia (`importar`, con simulación por defecto y alta opcional de equipos). Idea propuesta por la comunidad en LinkedIn.

## 1.0.0 · 2026-12
Primera versión pública, como software libre (licencia MIT).

- **README** reescrito como guía paso a paso («Empezar en 15 minutos») y apartado de uso diario.
- **Auditoría:** cada hallazgo incluye cómo corregirlo; nuevo informe HTML (`-f html`); los fabricantes no soportados salen como «no auditado» y no cuentan como hallazgos.
- **Copias:** si repites la copia el mismo día, se compara con la anterior de ese día y detecta los cambios.

- **Windows:** probado en Windows; instrucciones de instalación paso a paso (Python, permisos de PowerShell, carpeta de trabajo) y de credenciales en PowerShell.
- **`.gitignore`** que excluye el inventario, las copias y los informes, para no subir datos de tu red por error.

- **Nuevo:** `inventory.py`, inventario de modelo, versión y número de serie, con resumen de versiones y exportación para @NetAlertES_bot (`/importar`).
- **Nuevo:** `mass_change.py`, cambios masivos con simulación, copia previa, detección de errores, parada ante el primer fallo, guardado y diff.
- **Nuevo:** `compare_configs.py`, comparación entre ficheros, entre fechas de un equipo o contra una plantilla, con informe HTML.
- **Auditoría:** soporte de HPE Aruba AOS-CX; reglas nuevas para NX-OS (SNMPv3 sin cifrado, comprobación de contraseñas, NX-API, servidor HTTP) e IOS (`exec-timeout 0`, `ip source-route`, `login block-for`).
- **Credenciales por grupo** (`NETKIT_USER_<GRUPO>`…), para redes o clientes con usuarios distintos; se piden una sola vez antes de conectar.
- **Nuevo:** `containerlab_inventory.py`, que genera el inventario a partir de un laboratorio de Containerlab.
- **Equipos antiguos:** Paramiko 3.x fijado para conectar con equipos que solo ofrecen claves SSH DSA o RSA/SHA-1 (probado con Extreme EXOS 32.7); mensaje de error claro cuando falla por esto.
- **Inventario:** los Cisco con versión 16.x o superior se identifican como IOS XE aunque `show version` no lo diga (por ejemplo, IOL).
- **Log más limpio:** sin trazas internas de Paramiko.
- **EXOS:** la copia ya no se corta a medias cuando el nombre del equipo aparece en la configuración (`sysName`); se espera el prompt completo (`exos1.12 #`).
- Aviso cuando varios grupos del inventario van a compartir las credenciales que se piden por teclado.
- Log limpio: los mensajes de conexión de Paramiko ya no salen en pantalla.
- **MikroTik RouterOS:** inventario (identidad, versión, modelo y número de serie), copias con `/export terse` y detección en Containerlab.
- Probado en laboratorio (Containerlab) con Cisco IOL 17.18, Extreme EXOS 32.7 y Nokia SR Linux 26.7.
- **Tests** sin ruido en pantalla: solo el resultado.
- **Backups:** se guarda la configuración tal cual y se compara sin marcas de tiempo; git funciona aunque el usuario no tenga identidad configurada.
