# NetKit · Herramientas para técnicos de redes multivendor

Software libre y gratuito (licencia MIT). Úsalo, modifícalo y compártelo.

Cinco scripts en Python para las tareas que más tiempo quitan al gestionar redes con equipos de varios fabricantes: copias de configuración, inventario de versiones, cambios masivos, comparación de configuraciones y auditoría de buenas prácticas.

| Script | Para qué | Necesita conexión a los equipos |
|---|---|---|
| `backup_configs.py` | Copia diaria de configuraciones, con detección de cambios y versionado en git | Sí (SSH) |
| `inventory.py` | Modelo, versión y número de serie de cada equipo; resumen de versiones para planificar upgrades | Sí (SSH) |
| `mass_change.py` | Aplicar el mismo cambio a muchos equipos con simulación, copia previa, parada ante error y diff | Sí (SSH) |
| `compare_configs.py` | Diferencias entre dos ficheros, entre fechas de un equipo o contra una plantilla; informe HTML | No |
| `audit_config.py` | Revisión de buenas prácticas (Telnet, SNMP, NTP, syslog, troncales, BPDU guard…) con informe | No |

**Fabricantes:** Cisco (IOS, IOS XE, NX-OS, ASA), Extreme EXOS, Huawei VRP, HPE (ProCurve, Comware), Aruba (ArubaOS, AOS-CX), Juniper, Fortinet, Palo Alto y MikroTik RouterOS. En RouterOS 7 la copia no incluye contraseñas ni claves (el `/export` las omite); en RouterOS 6 sí, así que guarda esas copias con cuidado. La auditoría cubre Cisco IOS/IOS XE/NX-OS, Huawei VRP, Extreme EXOS y Aruba AOS-CX.

## Empezar en 15 minutos

Sigue estos pasos en orden. Los comandos son para Linux y macOS; en Windows, mira el recuadro de cada paso.

### 1. Instalar

Requisitos: Python 3.9 o superior y acceso SSH a tus equipos.

Descarga NetKit de una de estas dos formas:
- **Zip:** descárgalo desde la página de *Releases* de GitHub, descomprímelo y entra en la carpeta (`cd netkit-1.0.0`).
- **Git:** `git clone https://github.com/netalertes/netkit.git && cd netkit`

Dentro de la carpeta, prepara Python (solo se hace una vez):

```bash
python3 -m venv .venv                    # crea un entorno de Python solo para NetKit
source .venv/bin/activate                # lo activa: verás (.venv) al principio de la línea
pip install -r requirements.txt          # instala las librerías (Netmiko para SSH, entre otras)
python3 -m unittest discover -s tests    # comprobación: al final debe poner OK
```

> **Windows (PowerShell):**
> 1. **Python:** Windows no lo trae. Instálalo desde [python.org](https://www.python.org/downloads/windows/) marcando **«Add python.exe to PATH»**, o con `winget install Python.Python.3.12`. Después **cierra y vuelve a abrir PowerShell** y comprueba que funciona con `py --version`.
> 2. Abre **PowerShell normal**: no hace falta ejecutarlo como administrador, y si lo haces empieza en `C:\Windows\system32`. Entra primero en la carpeta de NetKit, por ejemplo `cd C:\netkit\netkit-1.0.0`.
> 3. Solo la primera vez, permite los scripts del entorno: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` (contesta **S**).
> 4. `py -m venv .venv` · `.venv\Scripts\Activate.ps1` · `pip install -r requirements.txt` · `python -m unittest discover -s tests`
>
> Con el entorno activado (verás `(.venv)` al principio de la línea), escribe `python` donde este README pone `python3`, y `\` en lugar de `/` en las rutas.
>
> Si `py` sigue sin reconocerse, usa la ruta completa para crear el entorno: `& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -m venv .venv`. Una vez activado, ya funciona `python`.

### 2. Decir qué equipos tienes

Copia el inventario de ejemplo y edítalo con tus equipos:

```bash
cp inventory.example.csv inventory.csv
nano inventory.csv          # o el editor que prefieras
```

```
name,host,device_type,port,command,group
core-01,10.0.0.1,cisco_xe,22,,core
acc-01,10.0.10.21,extreme_exos,22,,acceso
```

| Columna | Qué poner |
|---|---|
| `name` | El nombre con el que saldrá el equipo en los informes |
| `host` | Su IP o nombre DNS |
| `device_type` | El tipo de equipo: `cisco_ios`, `cisco_xe`, `cisco_nxos`, `cisco_asa`, `extreme_exos`, `huawei`, `hp_procurve`, `hp_comware`, `aruba_os`, `aruba_aoscx`, `juniper_junos`, `fortinet`, `paloalto_panos`, `mikrotik_routeros`… |
| `port` | El puerto SSH (normalmente 22) |
| `command` | Déjalo vacío. Solo si quieres otro comando para sacar la configuración |
| `group` | Para agrupar equipos (por zona, fabricante o cliente). Sirve para lanzar los scripts sobre un grupo (`-g acceso`) y para usar credenciales distintas por grupo |

Las líneas que empiezan por `#` se ignoran. **Nunca pongas contraseñas en este fichero.** Comprueba que lo lee bien, sin conectarse a nada:

```bash
python3 backup_configs.py --dry-run
```

### 3. Credenciales

Si no haces nada, NetKit te pide usuario y contraseña al arrancar y los usa para todos los equipos. Si cada grupo usa un usuario distinto, defínelos antes con variables de entorno. Duran mientras tengas abierta la terminal y no se guardan en ningún sitio:

```bash
export NETKIT_USER=backup NETKIT_PASS='...'                   # para todos los equipos
export NETKIT_USER_CORE=admin NETKIT_PASS_CORE='...'          # solo para el grupo "core"
export NETKIT_SECRET='...'                                    # enable, si hace falta
```

El nombre del grupo va en mayúsculas y con `_` en lugar de `-`: el grupo `cliente-a` usa `NETKIT_USER_CLIENTE_A`. Te recomiendo un usuario de solo lectura para las copias y el inventario.

> **Windows (PowerShell):** `$env:NETKIT_USER = "backup"; $env:NETKIT_PASS = "..."`

### 4. Primera copia de seguridad

```bash
python3 backup_configs.py --git
```

Al terminar verás «Correctos: N/N». Las copias quedan en `backups/<fecha>/`, con un fichero por equipo y un informe, y cada ejecución se guarda en el histórico de git (`git -C backups log`). Si repites la copia después de un cambio, te dirá «Con cambios: 1» y dejará un `.diff` con lo que ha cambiado.

### 5. Lo demás

```bash
python3 inventory.py                                                  # modelos, versiones y números de serie
python3 audit_config.py backups/<fecha>/ -f html -o auditoria.html    # informe de buenas prácticas, ábrelo en el navegador
python3 compare_configs.py <fichero1> <fichero2> --html comparacion.html
python3 mass_change.py -c cambios.cmds -g <grupo>                     # simula un cambio; añade --apply para aplicarlo
```

Cada uno se explica en detalle más abajo.

## Uso diario

Cada vez que abras una terminal nueva, entra en la carpeta y activa el entorno antes de nada:

```bash
cd netkit && source .venv/bin/activate        # Windows: cd netkit; .venv\Scripts\Activate.ps1
```

Las variables de credenciales también hay que volver a definirlas (o dejar que te las pida). Las carpetas de `backups/`, `inventario/` y `cambios/` llevan la fecha en el nombre: para auditar o comparar las de otro día, usa esa fecha (`ls backups/` para verlas).

**¿Tienes un laboratorio con Containerlab?** Genera el inventario directamente, con un grupo por fabricante:
```bash
sudo containerlab inspect --all --format json | python3 containerlab_inventory.py > inventory.csv
```

---

## backup_configs.py · Copias de configuración

```bash
python3 backup_configs.py --dry-run          # comprueba el inventario
python3 backup_configs.py -w 10 --git        # copia todo, 10 equipos en paralelo, y lo versiona en git
```

- Guarda `backups/AAAA-MM-DD/<equipo>.cfg` y un `_informe.csv` con el resultado de cada equipo.
- Compara con la copia anterior **ignorando las marcas de tiempo** y deja un `<equipo>.diff` solo si hay cambios reales.
- Sale con código 2 si algún equipo falla, para que lo detecte tu monitorización.

Copia diaria con cron:
```cron
30 2 * * * cd /opt/netkit && NETKIT_USER=backup NETKIT_PASS='...' .venv/bin/python backup_configs.py --git >> backup.log 2>&1
```

## inventory.py · Inventario de versiones

```bash
python3 inventory.py -w 10
```

Genera en `inventario/AAAA-MM-DD/`:
- `inventario.csv` y `inventario.json`: equipo, hostname, modelo, versión, número de serie y uptime.
- `resumen_versiones.txt`: cuántos equipos hay en cada versión y de qué modelos. Es lo que necesitas para planificar una campaña de actualización.
- `netalert_importar.txt`: tus plataformas y versiones listas para pegar en **@NetAlertES_bot** con `/importar`. Así el bot te avisa solo de las vulnerabilidades que afectan a tus versiones.

## mass_change.py · Cambios masivos seguros

Escribe los comandos en un fichero. Si son distintos por fabricante, usa secciones:

```
# cambio_ntp.cmds
[cisco_ios]
ntp server 10.0.0.1
[extreme_exos]
configure sntp-client primary 10.0.0.1 vr VR-Default
[huawei]
ntp-service unicast-server 10.0.0.1
```

```bash
python3 mass_change.py -c cambio_ntp.cmds -g acceso                    # 1. SIMULACIÓN: muestra qué se enviaría
python3 mass_change.py -c cambio_ntp.cmds -g acceso --apply --save     # 2. aplica, tras escribir APLICAR
```

Para cada equipo: copia previa (`.antes.cfg`), envío de comandos, **detección de errores** en la respuesta (`% Invalid input`, `Error:`, `syntax error`…), guardado opcional, configuración final (`.despues.cfg`) y `.diff`.

- **Por defecto se para en el primer error**, para no extender un fallo a toda la red. `--continue-on-error` lo desactiva.
- **Por defecto va equipo a equipo.** Con `-w 5` trabaja en paralelo; ante un error deja de lanzar equipos nuevos.
- **Juniper, Palo Alto e IOS XR:** si no hay errores, hace `commit`; si los hay, descarta el candidato y no confirma nada.
- Si tu usuario necesita `enable` para entrar en configuración (Cisco), añade `--ask-secret` o define `NETKIT_SECRET`.
- Todo queda en `cambios/AAAAMMDD-HHMMSS/` con un `_informe.csv`. Ese material sirve como evidencia para la gestión de cambios.

Recomendación: prueba primero con `-g` sobre un grupo pequeño de equipos y revisa los diffs antes de lanzarlo sobre toda la red.

## compare_configs.py · Comparador

```bash
# Dos ficheros
python3 compare_configs.py antes.cfg despues.cfg

# Un equipo entre fechas (usa las copias de backup_configs.py)
python3 compare_configs.py --device core-01                                   # última copia contra la anterior
python3 compare_configs.py --device core-01 --from 2026-11-01 --to 2026-11-21

# Consistencia: ¿los switches de acceso siguen la plantilla?
python3 compare_configs.py --reference plantilla_acceso.cfg backups/2026-11-21/acc-*.cfg --html consistencia.html
```

En modo consistencia ignora lo que es propio de cada equipo: hostname, IPs, descripciones, ubicación SNMP, banner… Añade tus propias excepciones con `--ignore 'regex'`. El informe HTML muestra las diferencias lado a lado y se puede adjuntar a un cambio o a una auditoría.

## audit_config.py · Auditoría de buenas prácticas

```bash
python3 audit_config.py backups/2026-11-21/                          # en pantalla
python3 audit_config.py backups/2026-11-21/ -f html -o auditoria.html  # informe para el navegador o para imprimir en PDF
python3 audit_config.py backups/2026-11-21/ -f md -o auditoria.md      # para pegar en una wiki (GitLab, Confluence…)
python3 audit_config.py backups/2026-11-21/ -f csv -o auditoria.csv --min-severity MEDIA
```

Cada hallazgo incluye **cómo corregirlo** con el comando del fabricante. Son orientativos: revisa la sintaxis para tu versión y pruébalos antes en un laboratorio. Los equipos de fabricantes que la auditoría no soporta salen como «no auditado» y no cuentan como hallazgos.

| Gravedad | Controles |
|---|---|
| ALTA | Telnet activo · `enable password` · comunidades SNMP `public`/`private` · SNMP de escritura |
| MEDIA | VTY sin ACL · sin SSH v2 · usuarios con `password` · servidor HTTP · SNMP sin ACL · SNMPv3 sin cifrado · sin syslog · sin NTP · troncales con todas las VLAN · puertos de acceso sin BPDU guard · sesiones sin `exec-timeout` · comprobación de contraseñas desactivada (NX-OS) · API REST en lectura-escritura (AOS-CX) |
| BAJA | sin `service password-encryption` · sin AAA · sin banner · STP no rápido · puertos en VLAN 1 · puertos sin descripción · `ip source-route` · sin `login block-for` · NX-API activo |

Sale con código 1 si hay hallazgos de gravedad ALTA. Son comprobaciones de buenas prácticas sobre el texto de la configuración, no un escáner de vulnerabilidades.

## netbox_sync.py · Sincronización con NetBox

Para quien usa [NetBox](https://github.com/netbox-community/netbox) como fuente de verdad. Funciona en los dos sentidos y no necesita instalar nada más (solo la librería estándar de Python). Las configuraciones siguen en git: en NetBox solo se apunta la fecha de la última copia.

```bash
export NETBOX_URL=https://netbox.ejemplo.local
export NETBOX_TOKEN=...      # en Windows: $env:NETBOX_TOKEN = "..."  (si no lo pones, se pide al ejecutar)

# NetBox → NetKit: genera el inventario a partir de los equipos de NetBox (solo lectura)
python3 netbox_sync.py exportar -o inventory.csv --site hospital-1 --group-by role

# NetKit → NetBox: vuelca número de serie, versión y fecha de la última copia
python3 netbox_sync.py preparar --apply                                       # una vez: crea los campos personalizados
python3 netbox_sync.py importar -i inventario/2027-01-20/inventario.csv          # simulación: muestra los cambios
python3 netbox_sync.py importar -i inventario/2027-01-20/inventario.csv --apply  # los aplica
```

- **exportar** toma la IP principal de cada equipo y deduce el `device_type` de Netmiko por la plataforma o el fabricante (o del campo personalizado `netkit_device_type`, si existe, que manda sobre lo demás). Los equipos sin IP principal o con plataforma desconocida salen comentados al principio del CSV, con el motivo.
- **importar** solo actualiza los equipos que ya existen. Con `--create --site <slug>` da de alta los que faltan, con su fabricante, modelo, rol y plataforma, y una interfaz virtual `gestion` con la IP de gestión como IP principal. NetKit no crea sitios.
- Sin `--apply` no se toca NetBox. Para exportar basta un token de solo lectura; usa uno de escritura solo para importar.
- Vale tanto el token v2 de NetBox 4.5 o posterior (`nbt_…`, cópialo entero) como el v1 antiguo.
- Probado con NetBox 4.7; también debería funcionar con 3.6 o posterior.

---

## Equipos antiguos (error "no acceptable host key")

Algunos equipos con firmware antiguo solo ofrecen claves SSH que las versiones recientes de Paramiko (la librería SSH que usa Netmiko) ya no aceptan, como DSA o RSA con SHA-1. NetKit lo indica en el informe con el texto "algoritmos SSH antiguos". Hay dos soluciones:

NetKit ya instala por defecto una versión de Paramiko compatible con esos equipos (`requirements.txt`). Si aun así aparece el error, normalmente es porque el entorno tiene otra versión instalada: ejecuta `pip install -r requirements.txt` dentro del entorno virtual de NetKit. A medio plazo, lo recomendable es generar en el equipo una clave RSA o ECDSA nueva o actualizar su firmware.

## Flujo recomendado

1. **Cada noche:** `backup_configs.py --git` + `audit_config.py -f html` sobre la copia del día.
2. **Cada semana:** `inventory.py` y carga en el bot con `/importar` para recibir solo las vulnerabilidades que afectan a tus versiones. Si usas NetBox, `netbox_sync.py importar --apply` para mantenerlo al día.
3. **En cada cambio:** `mass_change.py` (simulación → aplicar) y `compare_configs.py --device` para documentar el antes y el después.

## Licencia, dudas y contribuciones

- **Licencia MIT** (ver `LICENSE`): puedes usarlo gratis, también en tu empresa o con clientes, modificarlo y redistribuirlo. Se ofrece tal cual, sin garantía: pruébalo antes en un laboratorio y revisa siempre lo que vas a aplicar con `mass_change.py`.
- **Fallos y sugerencias:** abre una *issue* en GitHub indicando la versión de NetKit, el fabricante y modelo del equipo y el error del informe. Respondo cuando puedo: es un proyecto personal.
- **Contribuciones:** las *pull requests* son bienvenidas, sobre todo nuevos fabricantes y reglas de auditoría. Incluye un test con una salida o configuración de ejemplo (sin datos reales de ninguna red).
- **Contacto:** netalertes@gmail.com
- **Tus datos no salen de tu equipo:** el `.gitignore` excluye el inventario, las copias y los informes para que no los subas por error a un repositorio público.

Autor: Luismi de Frutos · Alertas de vulnerabilidades de equipos de red en español: t.me/NetAlertES
