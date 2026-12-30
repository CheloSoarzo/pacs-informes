# PACS + Informes

Sistema para centros de imágenes (TC, rayos X, ecografía):

- **Almacenamiento DICOM** con [Orthanc](https://www.orthanc-server.com/): los equipos envían los estudios al PACS.
- **Visor web**: OHIF y Stone (diagnóstico, mediciones, MPR) + visor rápido integrado.
- **Informes**: plantillas por modalidad, dictado por voz o tipeo, guardado automático, firma del radiólogo, PDF con QR.
- **Entrega al paciente con link**: el paciente ve el informe, descarga el PDF y recorre las imágenes desde el celular. Opcional: clave de 6 dígitos. Botón para enviar por WhatsApp.
- **Rectificaciones con historial** y **auditoría** de accesos.
- **Flujo con transcripcionista**: el radiólogo graba un dictado de audio, la transcripcionista lo escucha (con atajos de teclado y velocidad ajustable) y lo envía a validación, y el radiólogo valida, uno a uno o en lote.
- **Radiólogo asignado y tiempo sin informar**, con estudios urgentes y alertas de color.
- **Frases de hallazgos y conclusiones** con atajos (`.normal` + espacio).
- **Correo al paciente** con el PDF adjunto (manual o automático al validar) y **registro de entregas**: retiro, CD, placas, informe impreso.
- **Notas con adjuntos**, historial del paciente, filtros guardados, actualización automática, exportar a Excel y estadísticas.
- **Perfiles de permisos editables** (30 permisos), con un solo usuario por persona para la app y el visor. Vienen 10 perfiles listos, iguales a los de pacs4me. Cualquier usuario se puede limitar a ciertos centros.

```
Equipos (CT/RX/US) ──internet, puerto DICOM con lista blanca──▶ Orthanc ◀── OHIF / Stone (pacs.tucentro.cl)
                                     ▲
                                     │ API REST
                              App de informes (informes.tucentro.cl) ──▶ link paciente /r/xxxx
```

> **¿Solo quieres verlo funcionando?** Sigue [DEMO_RENDER.md](DEMO_RENDER.md) para levantar una demo gratis en Render con estudios de ejemplo.

## Requisitos

- Un servidor Linux (en la nube o en el centro) con Docker y Docker Compose.
- Dos subdominios apuntando a la IP del servidor (ej. `informes.tucentro.cl` y `pacs.tucentro.cl`).
- Disco suficiente para las imágenes (como referencia, una TC puede pesar 100–500 MB).

## Instalación

```bash
cp .env.example .env
nano .env                 # cambia TODAS las contraseñas, dominios y datos del centro
docker compose up -d --build
```

- Entra a `https://informes.tucentro.cl` con `ADMIN_USER` / `ADMIN_PASSWORD`.
- El PACS y los visores (`https://pacs.tucentro.cl`) usan el mismo inicio de sesión.

Luego, en **Usuarios**, crea a cada persona con su rol. A los radiólogos agrégales título, registro y una imagen PNG de su firma.
Para poner el logo en el PDF, deja un archivo `data/informes/logo.png`.

## Perfiles y permisos

Cada usuario tiene un **perfil** y cada perfil es una lista de permisos que el administrador edita en
*Administración → Perfiles y permisos*. Vienen estos perfiles iniciales:

| Perfil | Qué hace |
|---|---|
| Administradores | Todo (siempre tiene todos los permisos) |
| Radiólogos | Dictan, informan, validan (también en lote), rectifican los suyos, entregan |
| Transcripcionistas | Escuchan dictados, redactan y envían a validación |
| Transcripcionistas - Avanzado | Lo anterior + asignar radiólogos, plantillas, frases, entrega |
| Tecnólogos | Visor, descargar, subir al PACS, notas |
| Tecnólogos de Ecografías | Como tecnólogos + dejar mediciones en borrador |
| Técnico | Notas y datos de contacto |
| Secretarias de Recepción | Links, correo, registro de entregas, exportar |
| Entrega de Exámenes | Como secretarias + anular entregas |
| Médicos de Consultas | Solo los exámenes que ellos solicitaron, ya validados, con visor |

- **Centros**: en cada usuario puedes indicar qué centros ve (según el nombre de institución que envía el equipo). Vacío = todos.
- **Médicos de consulta**: se indica su nombre como aparece en el campo «médico solicitante» de los exámenes (ej. `CAROLINA ROJAS`).
- Solo quien tiene «Ver informes no validados» ve borradores; el resto ve el informe recién cuando está validado.
- El visor (OHIF/Stone) usa el mismo login y respeta estos permisos. `COOKIE_DOMAIN` debe ser el dominio común (ej. `.tucentro.cl`).


## Instalación en la nube

1. **Servidor**: una máquina virtual Linux (Ubuntu 24.04) en el proveedor que prefieras. Para empezar, 4 vCPU, 8 GB de RAM y un disco de datos separado para las imágenes, que puedas ampliar. Elige una región cercana (Santiago o São Paulo) para que los estudios suban rápido.
2. **DNS**: crea `informes.tucentro.cl` y `pacs.tucentro.cl` apuntando a la IP pública del servidor.
3. **Firewall** del proveedor: abre 80 y 443, y el puerto DICOM (ver «Recibir estudios por internet»). **Nunca abras 8042.**
4. **Equipos de los centros**: envían por internet al puerto DICOM con lista blanca (ver sección siguiente).
5. Instala Docker, copia este proyecto, crea `.env` y ejecuta `docker compose up -d --build`.
6. Configura los **respaldos automáticos** diarios (ver más abajo) hacia otro proveedor o almacenamiento.

## Instalación automática (Vultr, Oracle Cloud u otro servidor Ubuntu)

Un mismo servidor aloja **varios PACS independientes**, como los "servidores PACS" de pacs4me: cada uno con su
dirección web, sus usuarios, su base de datos, sus imágenes, su puerto DICOM y el nombre de su centro en los informes.
Ninguno ve los datos de otro, lo que también permite arrendar un PACS a un tercero.

1. Sube este proyecto a tu repositorio de GitHub (público, sin archivos `.env`).
2. Crea un servidor Ubuntu 24.04 (para 2-3 PACS chicos basta con 2 vCPU y 4 GB de RAM; para más, 8 GB o más).
   - **Vultr**: en «Additional Features → Cloud-Init User-Data» pega `servidor/cloud-init-vultr.sh`.
   - **Oracle Cloud**: en «Opciones avanzadas → Gestión» pega `servidor/cloud-init-oracle.sh`, y en la VCN abre
     TCP 80, 443 y 46429-46479.
   Antes de pegar, cambia la clave inicial y la lista `PACS_INICIALES` (ej. `rancagua:Centro Médico Rancagua;insi:INSI`).
3. Espera 10-15 minutos y entra a cada PACS en `https://<nombre>.<ip-con-guiones>.sslip.io`
   (ej. `https://rancagua.64-176-4-237.sslip.io`) con el usuario `admin`. Cambia la clave al entrar.
   No necesitas comprar un dominio para empezar.

El instalador (`servidor/instalar.sh`) instala Docker, crea una entrada web HTTPS compartida (Caddy), crea los PACS
iniciales con claves seguras, y programa el firewall DICOM cada 5 minutos y un respaldo diario de todos los PACS.
El registro queda en `/var/log/pacs-instalacion.log`.

### Administrar los PACS del servidor (comando `pacs`)

Por SSH o desde la consola web del proveedor, como root:

```
pacs lista                                   # PACS, estado, puerto DICOM, espacio usado y dirección
pacs nueva clinica-sur --centro "Clínica Sur" # crea un PACS nuevo (puerto DICOM y dirección automáticos)
pacs dominio rancagua pacs.cmrancagua.cl     # usar un dominio propio (debe apuntar a la IP del servidor)
pacs detener clinica-sur                     # suspende un PACS (los datos se conservan; la web muestra "suspendido")
pacs iniciar clinica-sur
pacs logs rancagua
pacs actualizar                              # baja la última versión de GitHub y reinicia todos
                                             # (también desde la web: Administración → Ajustes → Sistema)
pacs respaldo                                # respaldo manual (el automático corre cada noche)
```

Cada PACS vive en `/opt/pacs-instancias/<nombre>/` (su `.env` y su carpeta `data`). Los respaldos quedan en
`/opt/respaldos/<nombre>/`. Cada PACS usa unos 400-500 MB de RAM: un servidor de 4 GB aguanta 3-4 PACS chicos.

## Agenda unida al PACS

Cada centro puede tener su agenda en el mismo servidor, unida a su PACS: número de acceso por cita, worklist
para los equipos, clave del paciente al pagar con hoja de retiro, avance del examen en la agenda y portal del
paciente (`/paciente`, con RUT y clave). Comandos: `pacs agenda`, `pacs agenda-importar` y `pacs portal`.
Guía completa: **[AGENDA_Y_PACS.md](AGENDA_Y_PACS.md)**.

## Recibir estudios por internet (equipos de cada centro)

Los equipos envían directo a un puerto público del servidor, como en pacs4me, con tres protecciones:

1. **Puerto poco común** (`DICOM_PUERTO_PUBLICO`, por defecto 46429).
2. **Lista blanca en el PACS**: Orthanc solo acepta envíos de los equipos registrados en
   *Administración → Equipos DICOM*, y solo desde la IP pública de su centro (AE Title + IP).
3. **Firewall**: el puerto se abre únicamente a esas IPs; para cualquier otra dirección de internet está cerrado.

### Lo que necesitas

- Una **IP pública fija** en cada centro (pídela a tu proveedor de internet). Para ver la IP actual, abre https://ifconfig.me desde un PC del centro.
- El **AE Title** de cada equipo (está en la configuración DICOM del equipo, o te lo da el técnico). Cada equipo de un mismo centro debe tener uno distinto.

### Pasos

1. En `.env` define `DICOM_PUERTO_PUBLICO`, `SERVIDOR_IP_PUBLICA` y `FIREWALL_TOKEN` (una clave larga; la pantalla de equipos te sugiere una). Reinicia con `docker compose up -d`.
2. En el **firewall de tu proveedor de nube** (si lo tiene) permite el puerto `DICOM_PUERTO_PUBLICO` por TCP.
3. Activa el firewall automático del servidor (se actualiza cada 5 minutos con los equipos de la app):
   ```bash
   sudo ./firewall/sincronizar_firewall.sh        # prueba manual: debe decir "abierto solo para: ..."
   echo "*/5 * * * * root $(pwd)/firewall/sincronizar_firewall.sh >> /var/log/pacs-firewall.log 2>&1" | sudo tee /etc/cron.d/pacs-firewall
   echo "@reboot root sleep 60 && $(pwd)/firewall/sincronizar_firewall.sh >> /var/log/pacs-firewall.log 2>&1" | sudo tee -a /etc/cron.d/pacs-firewall
   ```
   (Docker se salta `ufw`, por eso el script usa la cadena `DOCKER-USER` de iptables.)
4. En la app, entra a *Administración → Equipos DICOM* y agrega cada equipo: nombre, centro, AE Title e IP del centro.
5. En cada equipo, crea un destino DICOM de almacenamiento (C-STORE) con:

| Campo en el equipo | Valor |
|---|---|
| IP / Host destino | IP pública del servidor (`SERVIDOR_IP_PUBLICA`) |
| Puerto | `DICOM_PUERTO_PUBLICO` (ej. 46429) |
| AE Title destino (llamado) | `PACS_AET` (ej. `PACS`) |
| AE Title propio del equipo | El mismo que registraste en la app |

6. Envía un estudio de prueba. Si no llega, revisa en orden: que la IP del centro no haya cambiado, que el AE Title coincida exactamente, y el registro `/var/log/pacs-firewall.log`.

> Importante: DICOM normal viaja **sin cifrar** por internet (igual que en pacs4me). Si algún equipo soporta DICOM TLS,
> conviene activarlo. Para máxima seguridad, la alternativa es un PC «puente» en cada centro que reenvía por HTTPS.

## Uso diario

1. El estudio llega solo a **Estudios** (*Pendiente*). Quien tiene el permiso lo **asigna** a un radiólogo y puede marcarlo **urgente** (uno a uno o seleccionando varios).
2. El radiólogo abre el estudio y **graba un dictado** (botón «● Grabar dictado»), o escribe o dicta directamente el texto.
3. La transcripcionista ve el dictado en **Dictados**, lo toma y lo transcribe. Usa F4 para reproducir o pausar, F3 y F6 para retroceder o adelantar 3 segundos, la velocidad ajustable, plantillas y frases. Luego lo **envía a validación**.
4. El radiólogo ve sus pendientes en **Por validar**, revisa y **valida**. También puede validar varios a la vez desde la lista.
5. Al validar se bloquea el informe, se genera el PDF (con firma e iniciales de transcripción) y el link del paciente. Si está activado y el paciente tiene correo, se envía automáticamente.
6. Secretaría entrega: link, WhatsApp, correo con PDF y registro de retiro, CD o placas.
7. Para corregir un informe validado: **Rectificar** (queda en el historial). Para retirarlo por error grave: **Invalidar** (desactiva el link).

Los tiempos en rojo indican estudios que llevan más horas sin informar que lo configurado en *Administración → Correo y ajustes*.

**Panel de la lista.** Un clic en un paciente abre abajo un panel con el audio del dictado (si tiene y si el
usuario puede escucharlo), las series del estudio y un minivisor (rueda del mouse para recorrer). Las flechas ↑ ↓
cambian de paciente y Enter abre el estudio.

**Pantalla de dictado.** Para el radiólogo, «Informar» abre una pantalla aparte, sin menú: a la izquierda el
radiólogo asignado, los datos del paciente, el estudio (con «Modificar» y «Notas»), los estudios anteriores
(«Comparar» los abre junto al actual en el visor) y la grabadora; las imágenes ocupan el resto de la pantalla.
F8 empieza o termina la grabación, aunque el foco esté en el visor. «Siguiente →» pasa al próximo estudio de la
lista y «✎ Escribir informe» abre la pantalla completa del estudio.

**Visor dentro del informe.** En la pantalla del estudio, a la izquierda, el médico tiene el visor diagnóstico (OHIF)
o Stone junto al editor: maneja los grises (ventana/nivel arrastrando con el clic izquierdo o con presets), recorre
cortes con la rueda e informa al lado. «⇔ Agrandar visor» le da más espacio a las imágenes y ⛶ lo pone en pantalla
completa. La elección se recuerda en cada computador. En el celular se usa la vista rápida.

**Subir un informe escrito fuera.** Si la transcripcionista escribió el informe en Word, en el estudio usa
«📄 Subir informe» (Word .docx, LibreOffice .odt, PDF con texto o .txt). El texto queda en el editor para revisarlo
y sigue el flujo normal (enviar a validación, firmar); el PDF final lo genera el sistema con el formato del centro.
Los .doc antiguos y los PDF escaneados no se pueden leer: hay que guardarlos como .docx.

**Corregir datos del paciente.** Doble clic en la fila del estudio (o «✎ Corregir datos» dentro del estudio) para
corregir nombre, RUT, fecha de nacimiento, sexo, examen, N° de examen y médico solicitante. Se corrige en el PACS
(imágenes DICOM) y en el informe, y queda en la auditoría con el dato anterior. Permiso «Corregir datos del
paciente» (de fábrica: tecnólogos, secretarías y entrega).
Si el RUT corregido ya existe en el PACS (ej. un equipo lo mandó con «-k» y otro con «-K»), los exámenes quedan juntos
con el nombre que ese paciente ya tenía. Si ese RUT es de otra persona, avisa y no cambia nada.
Si el nombre de las imágenes no coincide con el de la agenda (mismo RUT), la ventana lo propone con «Usar este nombre».

## Correo a pacientes

Configura en `.env` el servidor de correo saliente (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`,
`SMTP_FROM`). Con Gmail o Google Workspace usa `smtp.gmail.com`, puerto 587 y una *contraseña de aplicación*.
El asunto y el texto del correo se editan en *Administración → Correo y ajustes*, y ahí se activa el envío automático al validar.


## Dictado

Hay dos formas, y se pueden usar juntas:

- **Dictado de audio para transcripción** (como en pacs4me): se graba en el navegador y queda guardado en el estudio. Funciona en Chrome, Edge, Firefox y Safari.
- **Voz a texto** (F2): el texto aparece mientras hablas. Por defecto usa el reconocimiento de Chrome/Edge (el audio lo procesa Google/Microsoft). Comandos: "punto", "coma", "dos puntos", "punto aparte", "nueva línea".
- **Transcripción automática con IA (recomendado)**: en el servidor, `pacs dictado-ia activar` levanta un transcriptor Whisper propio (carpeta `transcriptor/`), compartido por todos los PACS y sin puertos abiertos: el audio no sale del servidor. Cada dictado nuevo se transcribe solo («Transcribiendo con IA…») y la transcripcionista encuentra el botón **«Usar texto de la IA»** para corregirlo escuchando el audio. Si falla, se reintenta hasta 3 veces y queda el botón «Reintentar»; si el servidor se reinicia, los pendientes se retoman solos. Con esto, la voz a texto (F2) también pasa a procesarse en tu servidor. Modelos: `small` (por defecto, liviano) o `medium` (más preciso, necesita más RAM). Revisa el estado con `pacs dictado-ia estado` y apágalo con `pacs dictado-ia desactivar`.
  También sirve cualquier servidor compatible con la API de OpenAI configurando `WHISPER_URL` a mano.


## Respaldos (importante)

Respalda a diario, idealmente a otro lugar (otro disco, otra nube):

```bash
docker compose exec -T postgres pg_dump -U orthanc orthanc | gzip > respaldo_indice_$(date +%F).sql.gz
sqlite3 data/informes/informes.db ".backup respaldo_informes_$(date +%F).db"
rsync -a data/orthanc/ /ruta/respaldo/orthanc/     # imágenes
```

Prueba restaurar un respaldo antes de pasar a producción.

## Seguridad y normativa

- Todo el tráfico va por HTTPS (Caddy obtiene los certificados solo).
- El puerto web de Orthanc no se publica: solo se llega a él a través de Caddy, que valida cada petición contra la app.
- Los links de pacientes tienen un token aleatorio, vencen (`LINK_DIAS_VIGENCIA`) y se pueden desactivar. Con `LINK_REQUIERE_CLAVE=true` además piden clave.
- Se registra en auditoría quién abrió cada estudio, quién firmó, y cada vez que un paciente abre su link.
- Revisa con tu asesor legal el cumplimiento de la Ley 20.584 (derechos del paciente y ficha clínica) y la ley de protección de datos personales, en particular dónde se alojan los datos y por cuánto tiempo se conservan.
- La "validación electrónica" del PDF es una firma electrónica simple. Si necesitas firma electrónica avanzada, se puede integrar después.

## Migrar desde el PACS actual

Pide a tu proveedor actual una exportación DICOM de tus estudios, o configura el PACS antiguo para enviar
(C-MOVE / C-STORE) su archivo a este Orthanc. Mientras tanto, ambos pueden funcionar en paralelo: configura los
equipos para enviar a los dos destinos.

## Probar sin servidor ni equipos

Incluye un Orthanc simulado con 3 estudios de ejemplo:

```bash
pip install flask requests reportlab pillow
python dev/mock_orthanc.py &
cd informes && ADMIN_PASSWORD=prueba12345 DATA_DIR=./data python app.py
# abrir http://localhost:8000  (usuario admin / prueba12345)
```

## Estructura

```
docker-compose.yml   Orthanc + PostgreSQL + app + Caddy
Caddyfile            HTTPS
.env.example         Configuración
informes/            App de informes (Flask + SQLite)
  app.py             Punto de entrada
  core.py            Configuración, sesión y utilidades
  permisos.py        Catálogo de permisos y perfiles iniciales
  servicios.py       Validar, enviar correo, entregas, asignación
  rutas_*.py         Pantallas (trabajo, estudio, público, PACS, administración)
  orthanc.py         Cliente del PACS
  pdf.py / correo.py PDF del informe y envío por correo
  db.py              Base de datos, migraciones, plantillas y frases iniciales
  templates/ static/ Interfaz
dev/mock_orthanc.py  PACS simulado para pruebas
dev/prueba_completa.py  Prueba automática de todo el flujo (97 verificaciones)
dev/smtp_falso.py    Servidor de correo falso para las pruebas
dev/prueba_equipos.py   Prueba de la lista blanca de equipos
firewall/            Script que abre el puerto DICOM solo a los centros registrados
```

## Próximos pasos posibles

Firma electrónica avanzada,
envío automático por WhatsApp Business, informes comparativos lado a lado, visores de escritorio (Weasis/RadiAnt).

### Compresión sin pérdida de las imágenes

`pacs comprimir` pasa las imágenes sin comprimir a **JPEG-LS sin pérdida** (el estándar DICOM para esto): el CT
queda típicamente 2 a 3 veces más liviano y los pixeles son exactamente los mismos. Cada imagen se verifica pixel a
pixel (huella SHA-256 de los pixeles antes y después); si no coincide, se repone la original. Los UID no cambian,
así que informes, links, portal y agenda siguen apuntando al mismo examen. Las imágenes ya comprimidas (ej.
ecografías en JPEG) no se tocan.

- `pacs comprimir insi --probar` comprime solo el primer estudio pendiente, para ver cuánto ahorra.
- `pacs comprimir` comprime todo lo pendiente de todos los PACS (se puede repetir: lo ya comprimido se salta).
- No se comprime al llegar (`IngestTranscoding` de Orthanc no verifica y con CR Fujifilm alteraba la imagen):
  la compresión se hace solo con verificación, cada noche.
- Desde la v1.1.74 también se comprimen las CR Fujifilm (probadas el 20/11/2026 en el visor diagnóstico). Si se
  necesitara excluir un equipo, se pone su fabricante en `COMPRESION_EXCLUIR` (ej. `FUJI`); con
  `pacs comprimir --descomprimir-fuji` las imágenes de esos equipos vuelven a sin comprimir (verificado).
- Cada noche (01:15) cron repasa con verificación lo que haya quedado sin comprimir. Registro en
  `/var/log/pacs-comprimir.log`.

### Disco frío (HDD) para los estudios antiguos

Un disco HDD de Vultr (Block Storage), compartido por todos los PACS del servidor, montado en `/mnt/frio` con una
carpeta por PACS. Cada mes se pasan ahí los estudios de meses anteriores: siguen apareciendo igual en la lista,
el visor y el portal, solo se abren un poco más lento. Lo nuevo siempre llega al disco rápido.

- Qué pasa: estudios de meses anteriores al mes en curso **ya informados** (firmados). Los pendientes se quedan
  en el disco rápido hasta que se firmen. Los importados (antes del 01/10/2026, `FRIO_IMPORTADOS_HASTA`) pasan
  siempre, y uno sin informe con más de 90 días (`FRIO_MAX_DIAS`) también.
- `pacs disco-frio preparar`: formatea (solo si está vacío, pide escribir FORMATEAR) y monta el disco nuevo.
- `pacs disco-frio activar <nombre>`: ese PACS empieza a usarlo (plugin Advanced Storage de Orthanc; reinicia
  su Orthanc unos segundos). Los PACS que no lo activan no cambian.
- `pacs disco-frio simular [nombre]`: qué se pasaría y cuánto pesa, sin mover nada.
- `pacs disco-frio probar <nombre>`: pasa un solo estudio, para revisarlo en el visor.
- `pacs disco-frio mover [nombre]`: pasa todo lo que corresponde. Cron: día 1 de cada mes a las 04:00.
- `pacs disco-frio estado`: espacio de los dos discos y última pasada. El correo de las 08:00 muestra el disco
  frío y avisa sobre el 80 %. El respaldo a Backblaze incluye el disco frío (`<pacs>/frio`).
- Registro en `/var/log/pacs-disco-frio.log`.

### Actualización automática

El servidor revisa GitHub cada 5 minutos (cron `pacs revisar`); si hay una versión nueva del PACS o de la agenda,
corre `pacs actualizar` solo y deja el resultado en la web del PACS (Sistema) y en `/var/log/pacs-actualizacion.log`.
Viene activada; se maneja con `pacs auto-actualizar si | no | estado`.

