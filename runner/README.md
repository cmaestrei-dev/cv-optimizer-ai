# Bot de postulación (LinkedIn y Computrabajo)

Corre en **tu computador**, con tu IP de casa y un navegador propio donde inicias sesión una vez. Busca vacantes
en LinkedIn y las pasa por la app: compatibilidad con tu perfil y CV a la medida de cada una. Todo queda en
**Postulaciones**, con el CV exacto.

Postula con la **«Solicitud sencilla»**: sube el CV hecho para esa vacante, responde el formulario y registra el
envío con ese CV. Empieza en **modo prueba** (`modo = "prueba"`): llega a la revisión, guarda una captura y descarta
sin enviar. Cuando las capturas se vean bien, cambia a `modo = "auto"`.

## Una sola vez

```bash
pip install -r requirements-bot.txt
python -m runner configurar      # crea ~/.config/cv-optimizer-bot/config.toml: pon la dirección de la app y tus búsquedas
python -m runner token           # pega el token (app → Perfil → Bot de LinkedIn → Crear token del bot)
python -m runner entrar          # abre un Chrome normal con el perfil del bot: entra a LinkedIn con correo y contraseña
```

Antes, carga tu perfil en la app (Perfil → Importar CV): sin tu experiencia el bot no puede hacer CVs ni responder.

## Cada día

```bash
python -m runner buscar          # busca, analiza y prepara el CV de cada vacante (--sin-cv: solo analizar)
python -m runner postular        # postula a las preparadas (--prueba: hasta la revisión, sin enviar; --max N)
                                 # --portal linkedin|computrabajo: solo ese portal (también en buscar)
```

Las capturas de cada revisión quedan en `~/.local/share/cv-optimizer-bot/capturas/`.

## Programarlo para que corra solo

```bash
python -m runner programar                      # cada día a las 9:17 y 15:47 (o --horas 8:05 14:40)
python -m runner programar --quitar             # dejar de correrlo solo
```

- Cada vuelta es `python -m runner diario`: busca y luego postula. Nunca corren dos vueltas a la vez, y si la búsqueda falla igual postula a lo ya preparado.
- Usa un temporizador de systemd de tu usuario (sin root), con el código de la carpeta desde donde lo programaste. Prográmalo desde una copia estable del repositorio, no desde una carpeta temporal.
- La ventana del bot se abre en tu sesión: el computador debe estar encendido y con tu sesión iniciada. Si estaba apagado a la hora, la vuelta corre al encenderlo.
- Lo que hace cada vuelta queda en `~/.local/share/cv-optimizer-bot/registro.log`. Al terminar te avisa en el escritorio: cuántas se enviaron, o si LinkedIn pidió una verificación o el bot perdió la sesión.

## Vacantes desde la bandeja de la app (alertas de LinkedIn por correo)

Antes de buscar en los portales, `buscar` revisa tu bandeja de la app y toma las vacantes de LinkedIn y Computrabajo
que todavía no vio. Llegan ya analizadas, por ejemplo desde las alertas de empleo por correo. Les aplica las mismas
exclusiones, compatibilidad mínima y topes. Lo que excluye o descarta queda «descartado» en la app con el motivo.

Es la forma recomendada de recibir vacantes de LinkedIn: su búsqueda pública frena las peticiones (429) desde una
IP de casa, y las alertas son un uso normal que no arriesga la cuenta. (Si aun así quieres buscar en LinkedIn, pon
`sesion = true` en unas pocas `[[busqueda]]` de LinkedIn: cuando la pública frena, el bot lee la primera página de la
búsqueda con «Solicitud sencilla» en su propio navegador, sin clics; es más actividad automatizada en tu cuenta, por
eso pocas.) Para activar las alertas:

1. En LinkedIn, crea alertas de empleo diarias para tus búsquedas.
2. En la app, Bandeja → «Alertas por correo» → activar: te da una dirección de reenvío.
3. En tu Gmail, crea un filtro que reenvíe a esa dirección los correos de `jobalerts-noreply@linkedin.com` (el código
   de confirmación de Gmail aparece en la app).

## Publicaciones de LinkedIn donde te etiquetan

Muchas vacantes no se publican como empleo, sino en publicaciones normales (texto o un afiche), y alguien te etiqueta
en ellas. Antes de buscar, cada vuelta lee el filtro «Menciones» de tus notificaciones de LinkedIn con la sesión del
navegador del bot, y cada publicación nueva una sola vez. Solo lee: no comenta, no reacciona y no abre los enlaces de la
publicación. LinkedIn los envuelve en `/safety/go/?url=…`, y de ahí se toma el destino.

- **Si enlaza una oferta de LinkedIn, Computrabajo, elempleo o Magneto,** la oferta va a la bandeja de la app y el bot la
  postula como las demás.
- **Si no,** la app analiza el texto de la publicación y sus imágenes: transcribe el afiche, sin inventar nada. Aplica
  tus mismas reglas: estafas, `[excluir]`, `[incluir]`, idioma y `compatibilidad_minima`. Si la vacante encaja, hace tu
  CV y te la manda por Telegram con cómo postular: el correo o el enlace que trae la publicación, o un aviso de revisarla
  si no lo dice. Para enviar tu CV a un correo, lo haces tú: el bot no manda correos por ti.
- **Lo que no parece una vacante** (sin palabras de empleo ni imágenes) no gasta IA.

Además, el bot caza solo vacantes publicadas como posts, un nicho que pocos aprovechan. Con `[publicaciones]` busca
cada frase en las publicaciones recientes de LinkedIn, las más nuevas primero, y lee las nuevas hasta `maximo` por
vuelta. Antes de gastar IA omite a quien busca empleo (#OpenToWork, «estoy buscando un nuevo empleo»), lo que no
tiene palabras de empleo y lo que no tiene ninguna palabra de `[incluir]`. Después de la app, también descarta lo que
es en otro país y no es remoto (Guayaquil, Lima, Madrid…).

```toml
[publicaciones]
buscar = ["estamos contratando desarrollador", "vacante desarrollador junior", "vacante practicante sistemas"]
periodo = "dia"   # dia (últimas 24 horas), semana o mes
maximo = 10       # publicaciones nuevas que se leen por vuelta
```

Para ver qué encontraría sin pasar nada a la app: `python -m runner menciones --prueba`. Para apagar las menciones:
`revisar_menciones = false`; para no buscar, quita `[publicaciones]`.

## Buk (Nequi, Ceiba, Quipux, La Pipol…), semiautomático

Desde el navegador del bot, Buk muestra un captcha visible al pulsar «Postular», y el bot no los resuelve. Por eso
el primer paso es tuyo y el resto lo hace el bot (autorizado por el dueño el 2026-11-27):

1. Abres la oferta, pones tu correo y pulsas «Postular». Buk te lleva al formulario, o te manda un correo con él.
2. Mandas al bot de Telegram `/buk` y el enlace del formulario: el de la barra de direcciones, que termina en
   `…/edit_attempt`. Si es una vacante que el bot no tenía preparada, agrega el enlace de la oferta separado por un
   espacio.
3. El bot, con un navegador aparte, hace el resto:
   - Llena el formulario: tus datos (con `nombre_completo` para nombres y apellidos), tu banco de respuestas
     (cédula y fecha de nacimiento, si las pusiste tú) y lo demás con la app.
   - Adjunta el CV de esa vacante y envía («Enviar Respuesta» → «Enviar» → «Éxito»).
   - Lee en tu correo, en solo lectura, el «Confirma tu correo para completar tu postulación» y pulsa «Confirmar
     correo».
   - Lo registra en la app y te avisa por Telegram.

Solo confía en el correo de Buk si cumple tres cosas: el primer `Authentication-Results` (el de Gmail) dice que
buk.co lo firmó, viene de la misma empresa del formulario, y el botón lleva a buk.co. Si falta una respuesta
obligatoria (por ejemplo, la fecha de nacimiento), no envía nada y te dice cuál. En modo prueba, llena el formulario
pero no lo envía. También se puede correr a mano: `python -m runner buk`.

## Postular por correo

Muchas vacantes (sobre todo en publicaciones) dicen «envía tu hoja de vida a seleccion@…». Con `[correo]`, el bot
postula por ti desde tu Gmail (autorizado por el dueño el 2026-11-26). Envía el CV de esa vacante y el mensaje que
escribe la app, verificado contra tu perfil, con tu firma, y usa el asunto que pida la vacante si lo dice. Después
la marca como enviada en la app («Correo o referido») y te avisa por Telegram con el destinatario y el asunto.

- Solo escribe a direcciones que estén en la vacante (en el texto de la publicación o en su afiche), nunca a las de
  los comentarios ni a las de «no responder».
- Máximo `tope_diario` correos al día, y nunca dos veces a la misma dirección en 30 días.
- Pasa por los mismos filtros que lo demás: estafas, `[excluir]`, `[incluir]`, idioma, país y compatibilidad mínima.
- En `modo = "prueba"` no envía nada; solo lo muestra.

Usa una **contraseña de aplicación** de Google, no la de tu cuenta: créala en https://myaccount.google.com/apppasswords
(necesita la verificación en dos pasos) y escríbela tú:

```toml
[correo]
remitente = "tu-correo@gmail.com"
tope_diario = 10
```

```bash
python -m runner correo --probar   # la pide sin mostrarla, la comprueba con Gmail y te envía un correo de prueba
```

Se guarda solo en `~/.config/cv-optimizer-bot/correo` (0600). Sin ella, esas vacantes te siguen llegando por
Telegram para enviarlas tú.

## Computrabajo

Las búsquedas con `portal = "computrabajo"` usan la búsqueda pública de Computrabajo Colombia (sin sesión):
`lugar` acepta Colombia, Remoto o una ciudad, y `dias` 1, 3, 7, 15 o 30. Tiene su propio tope y una compatibilidad
mínima en la tabla `[computrabajo]` (al final del archivo): debajo del mínimo, la vacante queda **descartada** en la
app, con el motivo, y no se le hace CV. Si Computrabajo frena las peticiones, solo su búsqueda espera 6 horas.

Para postular, `python -m runner postular` usa tu sesión de Computrabajo en el navegador del bot:

1. Sube el CV de la vacante a «Hoja de Vida en Word/PDF» y lo marca **por defecto**: es el que recibe la empresa,
   junto con tu hoja de vida en línea (que siempre se ve en su última versión).
2. Pulsa «Aplicar», que en Computrabajo envía de inmediato. Si la oferta tiene preguntas de filtro, las responde
   con el mismo banco y el mismo perfil que en LinkedIn; si alguna queda sin respuesta, no envía.
3. Comprueba que la oferta quede «Postulado» y deja otra vez por defecto tu CV general (`cv_general` en
   `[computrabajo]`), el que va cuando postulas tú a mano.

Computrabajo guarda como máximo 10 PDF. Para hacer espacio, el bot borra el más viejo que subió él; nunca el
general ni los tuyos (si no hay ninguno suyo, se detiene y te avisa). En modo prueba deja listo el CV y vuelve al
general sin pulsar «Aplicar».

Inicia sesión una vez en el navegador del bot (con el bot detenido):

```bash
python -m runner entrar computrabajo   # entra con tu correo y contraseña; cierra la ventana al terminar
python -m runner entrar magneto        # igual, para Magneto
python -m runner entrar elempleo       # igual, para elempleo
```

## Magneto

Las búsquedas con `portal = "magneto"` usan la búsqueda pública de Magneto, sin sesión. Trae 20 por página con la
oferta completa, así que no se abre cada una. `lugar` acepta Colombia, Remoto o una ciudad: en una ciudad sirven las
vacantes de esa ciudad y las remotas. Tope y compatibilidad mínima van en la tabla `[magneto]`.

Para postular usa tu sesión de Magneto en el navegador del bot:

1. Renueva la sesión abriendo el inicio de sesión de Magneto (vence en más o menos una hora). Si entraste con
   Google, se renueva sola; si no, el bot te pide `python -m runner entrar magneto`.
2. Hace las mismas consultas que la página antes de postular. Si Magneto dice que tu cédula ya se postuló a esa
   oferta (p. ej. con otra cuenta), se detiene: nunca cambia de cuenta.
3. Si la oferta tiene cuestionario de filtro, lo responde con el banco y tu perfil. Si una pregunta queda sin
   respuesta, no envía.
4. Envía la misma petición que el botón «Aplicar» y comprueba que la oferta quede postulada.

Magneto le muestra a la empresa **tu perfil de Magneto**, no un PDF por vacante: mantenlo al día (igual a tu
LinkedIn). El CV de la vacante queda en la app como referencia. En modo prueba responde todo y no envía.

## elempleo

Las búsquedas con `portal = "elempleo"` usan la búsqueda pública de elempleo, sin sesión, filtrada por fecha:
`dias` es 1 (hoy y ayer), 7, 15 o 30. `lugar` acepta Colombia, Remoto o una ciudad. elempleo no tiene búsqueda por
ciudad para todos los cargos, así que se busca en todo el país y se dejan las de esa ciudad y las remotas (casi
todas sus ofertas de tecnología son de Bogotá y Medellín). Tope y compatibilidad mínima van en la tabla `[elempleo]`.

Para postular usa tu sesión de elempleo en el navegador del bot (`python -m runner entrar elempleo`). Esa sesión
dura lo que dura el navegador: el bot deja su perfil de Chrome configurado para reabrir la sesión anterior, y así
no hay que entrar cada vez.

1. Abre la oferta y comprueba que tengas sesión y que no te hayas postulado ya.
2. Envía la misma petición que el botón «Postularme a oferta» (elempleo no hace preguntas de filtro) y comprueba
   que la oferta quede postulada.
3. Si la empresa pide seguir en su sitio, o un videocuestionario, no lo abre: te lo manda por Telegram (`/manuales`).
4. Si elempleo dice que tu hoja de vida está incompleta, se detiene.

elempleo le muestra a la empresa **tu hoja de vida de elempleo** (con el CV que tengas adjunto allá), no un PDF por
vacante: mantenla al día. En las ofertas de «postulación rápida», donde se elige qué PDF recibe la empresa, el bot
elige el primero que tengas adjunto (tu CV general) y no sube archivos.

## Analizar solo los cargos que te interesan

Cada vacante que el bot analiza gasta cupo de IA. Con `[incluir]`, las búsquedas en los portales solo analizan los
cargos con alguna de esas palabras; las demás se omiten sin gastar nada. Las palabras cortas («ti», «qa») cuentan
completas, y las largas, al comienzo de una palabra («desarroll» → «desarrollador»). Sin `[incluir]`, se analiza
todo. Las vacantes de la bandeja (alertas por correo) no pasan por este filtro: ya vienen analizadas.

## Vacantes en otros idiomas

Con `solo_idiomas = ["es"]` y `salvo_pais = "Colombia"` en `[excluir]`, el bot omite (antes de hacer el CV) las
vacantes escritas en otro idioma, salvo las de ese país: una oferta en inglés de Estados Unidos o en alemán de
Alemania se descarta en la app con el motivo; una en inglés en Medellín sigue. El idioma y el lugar salen del
análisis de la app.

Con `ingles_exigido_desde = "B2"` en `[excluir]`, el bot también omite, antes de hacer el CV, las vacantes con un
requisito obligatorio de inglés de ese nivel o más: B2, «avanzado», «upper intermediate», C1, «fluido» o
«bilingüe». Un inglés que la vacante solo pide como deseable no cuenta. Sirve para todos los caminos: portales,
bandeja, portales de empresas y publicaciones.

## El navegador del bot ocupado

Si al empezar una vuelta el navegador del bot está abierto (otra vuelta, o una ventana que abriste con
`entrar`), el bot espera hasta 30 minutos a que se cierre en vez de fallar.

## Portales de empresa en lote (Bancolombia)

Bancolombia usa SAP SuccessFactors: para entrar pide correo, contraseña y captcha, sin «mantener la sesión», y la
sesión dura poco. Por eso se postula en lote: el bot prepara las ofertas que encajan (análisis y CV), te avisa por
Telegram y, cuando corres

```bash
python -m runner lote bancolombia            # --prueba: llena todo sin pulsar «Aplicar»
```

abre su ventana en el acceso. Entras tú (contraseña y captcha) **sin cerrarla**, y el bot postula a cada pendiente:
cambia el currículum por el CV de esa vacante, responde las preguntas del puesto (tu banco, `respuestas` del
`[[vigilar]]` y la regla de experiencia), firma la declaración de conformidad con `firma`, pulsa «Aplicar» y lo
confirma en «Puestos solicitados (N)». Al final deja tu CV general en el perfil y te manda el resumen.

```toml
[[vigilar]]
nombre = "Bancolombia"
sitio = "https://empleo.grupobancolombia.com"
buscar = ["practicante", "software", "junior"]
postular = true
acceso = "https://career8.successfactors.com/career?company=…&loginFlowRequired=true&lang=es_ES"   # con sesión, lleva al perfil
firma = "Tu nombre completo"   # con esto autorizas aceptar la declaración de conformidad
respuestas = { "como te enteraste" = "Portal de empleo de Bancolombia" }
```

Si una pregunta se repite con la misma etiqueta, como los cinco «¿Cuál es el código de la práctica…?» de las prácticas
de Bancolombia, una respuesta con «|» se reparte en orden, un valor por campo, repitiendo si faltan: «SIS29|SIS22».
Lo que solo vale para una oferta, como los códigos que vienen en el PDF de esa práctica, va en `respuestas` del
registro de esa oferta en `estado.json`, con la vuelta parada. Esas respuestas mandan sobre las del portal.

## Vigilar portales de empresas

Algunas empresas publican solo en su propio portal, que pide una cuenta por empresa: Bancolombia y Ecopetrol usan
SAP SuccessFactors; Accenture, DXC, Kyndryl y Unisys, Workday; Mercado Libre, Eightfold. El bot vigila su búsqueda
pública en cada vuelta y te avisa (registro y Telegram) de las vacantes nuevas cuyo cargo
encaja. Además, la app analiza cada una (hasta 20 por vuelta): si llega a la compatibilidad mínima (60 por
defecto, `compatibilidad_minima` en cada `[[vigilar]]`), le hace el CV y te la manda por Telegram con el PDF, lista
para postular (`/manuales`). Si no llega, queda descartada en la app con el motivo. Por defecto encajan los cargos con una palabra de
tecnología (software, sistemas, tecnología, desarrollo, ciberseguridad, soporte, QA, datos…), así que «Practicante
en Tecnología» sí y «Practicante de Ciencias Económicas» no. Se descartan senior, líder, lead, arquitecto, gerente,
manager, expert y niveles III o IV.

```toml
[[vigilar]]
nombre = "Bancolombia"
sitio = "https://empleo.grupobancolombia.com"
buscar = ["practicante", "software", "junior", "tecnología"]
# incluir = [...]   # palabras del cargo que sí (opcional)
# excluir = [...]   # palabras del cargo que no (opcional)

[[vigilar]]
nombre = "Accenture"
portal = "workday"
sitio = "https://accenture.wd103.myworkdayjobs.com/AccentureCareers"   # la página de empleos de la empresa
pais = "Colombia"   # todas las del país; «buscar» es opcional

[[vigilar]]
nombre = "Mercado Libre"
portal = "eightfold"
sitio = "https://mercadolibre.eightfold.ai"
dominio = "mercadolibre.com"
pais = "Colombia"

[[vigilar]]
nombre = "Get on Board"   # bolsa de empleos de tecnología: cada oferta va con su empresa
portal = "getonbrd"
sitio = "https://www.getonbrd.com"
pais = "Colombia"   # las abiertas al país (también remotas para quien vive allí), del último mes
```

Muchas empresas publican en sistemas con una lista pública de ofertas; con la `cuenta` de la empresa en ese sistema
basta (sale en la dirección de su página de empleos):

```toml
[[vigilar]]
nombre = "Bold"
portal = "recruitee"          # también: greenhouse, lever, ashby, smartrecruiters, teamtailor, buk, gupy, muevete
sitio = "https://jobs.bold.co"  # Recruitee, Teamtailor, Buk y Gupy: la página de empleos; los demás usan «cuenta»
pais = "Colombia"

[[vigilar]]
nombre = "Addi"
portal = "ashby"
cuenta = "addi"               # jobs.ashbyhq.com/addi · Greenhouse: job-boards.greenhouse.io/<cuenta> ·
pais = "Colombia"             # Lever: jobs.lever.co/<cuenta> · SmartRecruiters: jobs.smartrecruiters.com/<cuenta>
```

Workday frena si se le pide seguido (HTTP 429), y el límite es por conexión, no por empresa: en cada vuelta el bot
revisa solo 3 portales de Workday (los que llevan más tiempo sin revisarse), con pausas largas, y si uno frena espera
a la próxima vuelta. En casi todos estos portales el bot no postula (piden cuenta o tienen captcha): te llegan por Telegram con su CV.
**Gupy** (Stefanini) también, con tu sesión: entra una vez con `python -m runner entrar gupy` (un Chrome normal: su
acceso tiene el captcha de Cloudflare, que no deja pasar la ventana que maneja el bot), completa tu hoja de vida de
Gupy y pon `postular = true` en su `[[vigilar]]`. Gupy envía esa hoja de vida (no un PDF por vacante); el bot responde
la información adicional y las preguntas de la empresa, y pulsa «Finalizar candidatura». Si pierde la sesión, te avisa.
**AIRA** (Grupo Falabella, `portal = "muevete"`) también, con tu sesión: entra una vez con `python -m runner entrar aira`.
El bot sube el CV de cada vacante, responde la expectativa salarial, los años de experiencia y el nivel de conocimiento
(Ninguno…Experto) y deja sin marcar «Guardar hoja de vida en mi perfil» y «Recibir alertas». Antes de llenar nada
comprueba que el formulario abierto sea el de esa vacante (AIRA a veces abre la última postulación que se eligió). Falabella pide además dos pruebas (personalidad e inteligencia, 25
minutos, valen 12 meses): esas las haces tú en «Mis postulaciones» de AIRA.
**Eightfold** (Mercado Libre, Softtek) también, sin cuenta: con `postular = true` el bot sube el CV de la vacante, llena tu
contacto (Eightfold lee el CV y a veces lo cambia: se corrige con el del perfil), país y código del teléfono, las
preguntas del puesto y las autorizaciones obligatorias (p. ej. el contacto por WhatsApp de Mercado Libre); nunca marca
«Guardar mis respuestas». Tiene reCAPTCHA invisible: si Google pide una verificación, la vacante te llega a ti.
**Workday** (Accenture, DXC, Kyndryl, Unisys…), con tu cuenta en cada empresa: crea la cuenta con correo y contraseña
(si la creaste con Google, ponle contraseña con «¿Ha olvidado su contraseña?»), pon `postular = true` en su `[[vigilar]]`
y corre `python -m runner lote unisys` (o `--prueba` para llenar todo sin enviar y guardar la captura de la revisión en
`capturas/`). Varias empresas en una sola sentada: `python -m runner lote accenture dxc kyndryl` (o `lote workday`,
todas): se abre una pestaña de inicio de sesión por empresa; entras en cada una (si no tienes contraseña, «¿Ha olvidado
su contraseña?» y el correo de Workday) y el bot postula en cada empresa apenas ve tu sesión. El bot nunca escribe ni
guarda tus contraseñas. Entras tú en la ventana del bot (tienes
15 minutos; si la sesión de antes sigue viva, no te la pide) y él postula a lo preparado: sube el CV de la vacante, llena «Mi experiencia» con tu perfil de la app (el autocompletado de
Workday lo lee mal), responde las preguntas con tu banco y la app, y acepta el aviso de privacidad.
**Greenhouse** (Clara, Cobre) y **Ashby** (Addi) también, sin cuenta (2026-11-28): con `postular = true` el bot llena tu
contacto, sube el CV de la vacante y responde las preguntas de la empresa con tu banco, tu perfil (LinkedIn, GitHub,
ciudad) y la app: las de ensayo («¿Por qué Clara?», «What excites you…») las escribe la app en el idioma de la pregunta,
con hechos de tu perfil y verificadas. Las preguntas opcionales quedan vacías y la casilla de «otras vacantes por 2
años» sin marcar. Tienen reCAPTCHA invisible: el bot no lo toca; si aparece un reto o piden un código del correo, la
vacante te llega a ti. En Greenhouse, «Location (City)» se elige entre las sugerencias con la ciudad de tu perfil; si
piden un archivo aparte del CV (p. ej. el certificado de notas), la vacante te llega con las respuestas listas; y una
aspiración en dólares solo se responde con una cifra del banco que nombre esa moneda (`"salary expectation (in us
dollars)" = "2000"`), nunca con la de pesos. Solo cuenta como enviada con la página de confirmación de Greenhouse.
**Teamtailor sí**: su formulario no pide cuenta ni captcha. Con `postular = true` en su `[[vigilar]]`, en cada vuelta el bot
postula solo a las que llegan a la compatibilidad mínima (hasta 10 por vuelta): responde las preguntas de la empresa con
tu banco y tu perfil, usa tu nombre, correo y teléfono del perfil de la app, sube el CV de esa vacante y marca solo el
consentimiento obligatorio de la política de privacidad (el de «futuras oportunidades» no). Si una pregunta queda sin
respuesta, no envía: te la pregunta por Telegram (`/preguntas`) y la reintenta cuando la respondes. Para probar sin
enviar: `python -m runner lote <empresa> --prueba`.
De Get on Board toma solo las de tecnología (por su categoría), sin experiencia, junior o semi senior, y descarta las
de ventas, las bilingües y las que están en inglés sin sede en el país.

`python -m runner vigilar` lo revisa ya. Para tener la cuenta de Bancolombia en el navegador del bot:
`python -m runner entrar bancolombia`.

## Telegram (avisos y control desde el celular)

Un bot de Telegram tuyo, que corre en tu computador (sin abrir puertos) y solo atiende tu chat:

```bash
python -m runner telegram configurar   # pide el token de @BotFather (oculto) y te da un código para emparejar
python -m runner telegram instalar     # lo deja escuchando siempre (servicio de systemd del usuario)
python -m runner telegram probar       # te envía un mensaje de prueba
```

- **Avisos:** al terminar cada vuelta te llega el resumen. También te avisa de lo que solo tú puedes hacer:
  verificaciones, una sesión perdida y preguntas de filtro sin respuesta.
- **Comandos:** `/estado`, `/hoy`, `/vuelta` (correr una ahora), `/pausar [horas]`, `/reanudar`, `/preguntas`,
  `/responder N texto`, `/manuales` y `/hecha N`.
- **Postulaciones manuales:** las que debes enviar tú (formulario con captcha, que pide cédula o cuenta propia) llegan por Telegram con el enlace, el CV en PDF y lo que pide el formulario. `/manuales` las lista y `/hecha N` marca una como enviada. Se agregan con `python -m runner manual URL --titulo … --empresa … --cv …`.
- **Respuestas:** lo que respondes queda en `respuestas_extra.json`, junto a tu banco. Las vacantes que se habían
  saltado por esa pregunta vuelven solas a la cola.
- **Seguridad:** el token queda en `~/.config/cv-optimizer-bot/telegram` (solo tú puedes leerlo) y nunca se
  imprime. El bot de Telegram no escribe el estado de las vueltas: las pausas van a `control.json`.

## Cómo responde el formulario

1. Lo que LinkedIn ya trae (tu correo, teléfono, respuestas anteriores) se deja.
2. Lo obligatorio que falte se busca primero en tu banco `[respuestas]` de la configuración (salario,
   disponibilidad, inglés…): la clave son partes de la pregunta separadas por `|`, sin tildes.
3. Lo demás lo responde la app con tu perfil, verificado contra él. «¿Cuántos años con X?» usa las fechas de tus
   empleos y se redondea hacia arriba (1 año y 11 meses → 2; decisión del dueño, 2026-11-27). Si tu perfil no muestra X, en las preguntas de experiencia decide
   `sin_evidencia`:
   - `"saltar"`: salta la vacante;
   - `"cero"`: «No», «0» o «Aún no tengo experiencia con eso»;
   - `"si"`: «Sí» y, en años, lo que muestre tu perfil o al menos `experiencia_por_defecto` (2 por defecto; en
     meses, ×12). Con opciones («1 a 2 años», «3 a 5 años»…) elige la que contiene ese número. Lo afirmas tú: úsalo
     solo si de verdad puedes responder por eso en una entrevista.

   Las demás preguntas (patrocinio de visa, dirección…) no cambian con esto: o las responde tu banco o tu perfil, o
   se salta la vacante.
4. Si una pregunta obligatoria queda sin respuesta, la vacante se salta y el bot te dice cuál era. Nunca responde al azar.

El CV: LinkedIn deja elegido el último que subiste. El bot sube el de la vacante, lo elige y, antes de enviar,
comprueba que sea ese; si no, salta la vacante. Cada CV subido queda en tu lista de currículums de LinkedIn.

## Reglas

- **Contraseña:** nunca se guarda la de LinkedIn. La sesión vive en `~/.local/share/cv-optimizer-bot/navegador`, cifrada con el llavero de tu sistema, y solo tu usuario puede leerla; trátala como un secreto.
- **Inicio de sesión:** se hace en un Chrome normal, porque LinkedIn rechaza iniciar sesión en una ventana automatizada. Luego el bot abre ese mismo perfil con el aislamiento normal de Chrome.
- **Captchas y verificaciones:** el bot nunca los resuelve ni intenta ocultarse. Si LinkedIn pide verificación o avisa su tope de solicitudes, postular se detiene 24 horas; si la búsqueda pública devuelve 429, solo la búsqueda espera 6 horas.
- **Tope y pausas:** el tope diario (`tope_diario`) se cuenta en `~/.local/share/cv-optimizer-bot/estado.json`, junto con las vacantes ya vistas, para no repetirlas. Entre dos envíos espera `pausa_entre_envios_seg` (por defecto de 2 a 4 minutos, al azar).
- **«Seguir a la empresa»** se desmarca siempre.
- **Riesgo:** las condiciones de LinkedIn (§8.2) prohíben los bots. El riesgo es la cuenta (restricción o cierre).

## Seguimiento de tus postulaciones

Al final de cada vuelta (o con `python -m runner seguimiento`), el bot mira, sin cambiar nada, qué pasó con tus
postulaciones en Computrabajo («HdV Vista», «Finalista», «Proceso finalizado»), elempleo («Mi proceso»), Gupy (paso
del proceso), Magneto («Mis procesos») y AIRA (Falabella). Lo nuevo te llega por Telegram («Novedades en tus
postulaciones») y pasa a la app: «En revisión» cuando una empresa vio tu hoja de vida o te pasó de etapa, «Rechazada»
si cerró el proceso, con lo que dice el portal como nota. Si hay dos postulaciones iguales (mismo cargo y empresa), no
adivina cuál fue: solo te avisa. Usa las sesiones del navegador del bot: si una se vence, ese portal se salta.
