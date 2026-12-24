# Sistema de Ventas

Sistema web de ventas para pequeños negocios: restaurantes, tiendas de ropa, librerías y útiles, peluquerías, bodegas, etc.
Responsivo y se puede instalar en el celular como app (PWA).

**Tecnologías:** Django 5.2 · AdminLTE 4 (Bootstrap 5) · HTMX · SQLite (desarrollo) / PostgreSQL (producción)

---

## Instalación en Windows (desarrollo)

Requisito: **Python 3.10 o superior** (marca "Add Python to PATH" al instalarlo).

Abre una terminal (PowerShell o CMD) en la carpeta del proyecto:

```powershell
cd "C:\proyectos\sist-vent"

# 1. Crear y activar el entorno virtual
python -m venv .venv
.venv\Scripts\activate

# 2. Instalar dependencias
pip install -r requirements.txt

# 3. Configuración: si no existe el archivo .env, créalo a partir del ejemplo
copy .env.example .env
#    (y cambia SECRET_KEY por una clave nueva)

# 4. Crear la base de datos y el usuario administrador
python manage.py migrate
python manage.py createsuperuser

# 5. Levantar el servidor
python manage.py runserver
```

Abre http://127.0.0.1:8000 e ingresa con el usuario que creaste.

> Si PowerShell no deja activar el entorno, ejecuta una vez:
> `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

### Probar desde el celular (misma red WiFi)

1. Averigua la IP de tu PC con `ipconfig` (por ejemplo `192.168.1.50`).
2. Agrégala en `.env`: `ALLOWED_HOSTS=localhost,127.0.0.1,192.168.1.50`
3. Levanta el servidor así: `python manage.py runserver 0.0.0.0:8000`
4. En el celular abre `http://192.168.1.50:8000`

> La opción **"Instalar app"** solo aparece con HTTPS (o en `localhost`).
> En la red local se ve y se usa igual, pero la instalación se probará cuando esté publicado con HTTPS.

---

## Copias de seguridad (importante)

Toda la información del negocio está en `db.sqlite3` y las fotos en `media/`. Si la PC se malogra o la roban, se pierde todo. Por eso:

- `respaldo.bat` (o `python manage.py respaldo`) crea un `.zip` con la base de datos y las fotos en la carpeta `respaldos/`, y deja los últimos 30.
- Para que sea **automático todos los días**: Programador de tareas de Windows → *Crear tarea básica* → *Diariamente* (por ejemplo a las 11 p. m.) → *Iniciar un programa* → elige `respaldo.bat`.
- **Facturación electrónica:** si la usas, programa también `reenviar.bat` cada hora (igual que el respaldo) para que lo que no se envió por falta de internet llegue a SUNAT dentro de los 3 días.
- Guarda los respaldos **fuera de la PC**: `respaldo.bat "C:\Users\TU_USUARIO\Google Drive\Respaldos"` (o OneDrive, o una USB).
- Para restaurar: cierra el sistema, descomprime el `.zip`, pon el `db.sqlite3` en la carpeta del proyecto y la carpeta `media/` junto a él.

## En la nube (DigitalOcean App Platform, una instancia por empresa)

Todo se configura con variables de entorno (ver `.env.example`):

- **Base de datos:** `DATABASE_URL` del clúster PostgreSQL (una base y un usuario por empresa). DigitalOcean hace respaldos diarios automáticos de la base.
- **Secretos:** `SECRET_KEY` y `CLAVE_CIFRADO` (distintas, largas, guardadas aparte). El token de Nubefact y el código del celular se guardan cifrados con `CLAVE_CIFRADO`: si se pierde, hay que volver a escribirlos.
- **Fotos:** `SPACES_BUCKET`, `SPACES_KEY`, `SPACES_SECRET`, `SPACES_ENDPOINT`, `SPACES_REGION` y `SPACES_CARPETA` (una carpeta por empresa). El espacio es privado: las fotos se ven solo dentro del sistema.
- **Proxy:** `PROXIES_CONFIABLES=1`.
- **Salud:** en la app, *Health check* HTTP en la ruta `/salud/` (responde «ok» si el sistema y la base funcionan). Con eso, DigitalOcean reinicia la app si se cae y puede mandar una alerta.
- **Avisos de errores:** `ALERTAS_CORREO`, `EMAIL_URL` y `CORREO_REMITENTE`: cada error del sistema llega por correo.
- **Trabajos programados:** `python manage.py reenviar_comprobantes` cada 15 minutos (si usa facturación) y `python manage.py respaldo --nube` una vez al día (copia extra de los datos en Spaces, fuera de la base).

**Empresa nueva:** después del primer despliegue (que corre `migrate`), en la consola de la app:

```
python manage.py crear_empresa --nombre "Bodega Doña Rosa" --rubro TIE --usuario rosa --nombre-admin "Rosa Mamani" --ruc 10456789012 \
    --segundo-paso correo --correo rosa@gmail.com
```

Deja los datos del negocio, los módulos de su tipo de negocio y el administrador principal con una clave temporal (se muestra una sola vez). Solo funciona en una base vacía. `--segundo-paso` es obligatorio y se decide con el cliente: `no` (solo la contraseña), `correo` (código al correo desde un equipo nuevo; necesita `--correo` y `EMAIL_URL`) o `app` (Google o Microsoft Authenticator). Se cambia después en Datos del negocio.

**Soporte** (en la consola de la app de esa empresa; queda en su bitácora):

```
python manage.py quitar_codigo --listar                 # quiénes tienen la app de códigos activa
python manage.py quitar_codigo rosa --nota "verifiqué su DNI"   # perdió el celular y los códigos de respaldo
python manage.py quitar_codigo --apagar                 # el negocio deja de pedir el segundo paso (p. ej., si falla el correo)
python manage.py desbloquear rosa                       # se bloqueó por claves equivocadas (o --todos)
python manage.py changepassword rosa                    # olvidó su contraseña
```

Antes de quitar un código o cambiar una clave, verifica que quien llama es la persona (llámala tú al número del contrato).

## Estructura

Ver [ARQUITECTURA.md](ARQUITECTURA.md).

## Avance

- [x] **Base** – Login con bloqueo, usuarios, roles y permisos, módulos activables, datos del negocio (rubro, logo, RUC), PWA instalable
- [x] **Productos** – Productos y servicios, categorías, variantes (talla, color, tamaño), códigos de barras, stock con kardex, importar y exportar Excel
- [x] **Punto de venta** – Venta rápida con lectora de códigos, variantes, cobro en efectivo con vuelto, Yape, Plin, tarjeta o mixto, ticket 80 mm y WhatsApp, ventas del día por método, anulaciones
- [x] **Caja** – Turno por cajero, ingresos y egresos, cierre con conteo de billetes y diferencia, historial
- [x] **Mesas** – Mapa de mesas en vivo, pedidos desde el celular con notas, envío a cocina, precuenta, cambiar y juntar mesas, cobro total o dividido, para llevar, propina opcional, pantalla de cocina con sonido
- [x] **Opciones al pedir y agotados** – Término, acompañamiento, adicionales con precio y cremas al pedir; platos u opciones agotados por el día
- [x] **Impresión** – Ticket, precuenta, comanda y cierre de caja del tamaño del rollo (80 o 58 mm)
- [x] **Clientes y fiado** – Clientes con DNI/RUC validado, venta al fiado con límite, pagos de deudas que entran a la caja, estado de cuenta, recordatorio por WhatsApp
- [x] **Reportes** – Ventas comparadas con el periodo anterior, por día/hora/día de la semana, lo más y lo menos vendido, categorías, personal y mozos, mesas y platos quitados, inventario y mermas, deudores, diferencias de caja y anulaciones; Excel
- [x] **Pagar antes o al final** – Al cobrar se envía a cocina lo que faltaba; la mesa puede quedar "Pagada" mientras siguen comiendo o esperan su plato, se puede seguir pidiendo y se libera cuando se van
- [x] **Delivery** – Módulo propio con su entrada en el menú, para restaurantes y tiendas (no necesita Mesas); también se crea desde Vender con el carrito armado. Pedidos por teléfono o WhatsApp: el cliente se reconoce por su celular, costo de envío, "paga con" y vuelto, repartidor, estados (preparando, en camino, entregado), hoja para el repartidor y reporte por repartidor
- [x] **Nivel de detalle de los pedidos** – Simple, con opciones o detallado: cada negocio usa solo lo que necesita
- [x] **Qué lleva cada plato** – Lo que lleva (pollo, papas, ensalada): quitar algo («SIN ENSALADA» en la comanda) o cambiarlo (papas por arroz); las opciones que vienen incluidas ya aparecen elegidas
- [x] **Menú del día** – Entrada y segundo que cambian cada día, con los platos de otros días a un toque, segundos con precio extra, agotados y texto listo para WhatsApp
- [x] **Partes iguales** – Dividir la cuenta entre N personas; cada una paga con su método (Yape, tarjeta, efectivo con su vuelto)
- [x] **Cortesías y descuentos** – Platos de la casa (todo o parte) y descuento en soles o % al cobrar, siempre con motivo; si el usuario no tiene permiso, un supervisor autoriza con su usuario y clave; todo queda en Reportes → Control
- [x] **Facturación electrónica** – Boleta o factura al cobrar (o después desde la venta), IGV por línea, QR, reenvío si no hay internet, nota de crédito al anular; modo prueba y conector Nubefact
- [x] **Rol Mozo** – En restaurantes: toma pedidos y entrega la precuenta; el cobro se hace en caja
- [x] **Mesas juntas** – Una cuenta puede ocupar varias mesas pegadas (familias); se separan o se liberan juntas
- [x] **Cocina, barra o mozo** – Cada categoría o producto dice dónde se prepara: cocina, barra (pantalla y comanda propias) o lo lleva el mozo directo (gaseosas)
- [x] **Aviso al mozo** – Suena y vibra en el celular cuando algo está listo para llevar
- [x] **Combos** – Un producto que trae otros (fijos y partes a elegir) a un precio especial; descuenta el stock de cada uno
- [x] **Cajas y series** – Varios puntos de cobro (Caja 1, Barra); cada uno puede tener su serie de boletas y facturas
- [x] **Factura al crédito** – Apagada por defecto. Factura con forma de pago Crédito y cuotas; cuenta corriente por cliente con vencidos, bloqueo de fiado si debe algo vencido, deudas incobrables y Excel mensual para el contador
- [x] **Tipo de negocio** – Cada rubro recomienda sus módulos, trae visibles solo las funciones que usa (variantes, combos, servicios, agotados; se marcan en Datos del negocio) y adapta palabras del menú (Carta, Venta rápida, Mensualidades…). Cambiar de rubro nunca oculta lo que ya se usa
- [x] **Cobranzas (mensualidades)** – Para academias, gimnasios y talleres: planes (mensual, quincenal, semanal, por número de cuotas o pago único, con matrícula), inscripciones con alumno distinto al que paga y precio con descuento, cuotas que se generan solas, cobro en caja con recibo (todo o a cuenta), adelantar periodos, bajas, exoneraciones, mora opcional, morosos y por vencer con WhatsApp, reporte mensual y Excel. Funciona sin el punto de venta
- [x] **Personal** – Una sola lista de quienes trabajan (con o sin usuario) para todo el sistema: agenda de citas, repartidores, «quién atendió» en Vender. Reporte único de Personal que se adapta al negocio (cobró, atendió, propinas, servicios, ocupación, entregas) y comisiones opcionales
- [x] **Reservas** – Para restaurantes: agenda por día con personas, mesa opcional y nota; aviso si la mesa ya está reservada; confirmación y recordatorio por WhatsApp; una o varias mesas (grupos grandes, se juntan solas); la mesa se ve «Reservada» en el mapa y al llegar se abre la cuenta; atrasadas y «No vino»; historial por celular
- [x] **Citas y agenda** – Para peluquerías, spas y consultorios: personal con servicios, horario semanal, refrigerio, días libres y vacaciones; agenda del día por columnas; horarios libres según la duración del servicio; si su persona de confianza está ocupada, la próxima hora con ella o quién más atiende a esa hora; «suele atenderse con»; WhatsApp; atender y cobrar en Vender; cliente sin cita: el trabajador registra lo que hizo y caja lo cobra desde «Servicios por cobrar»; cada trabajador con su usuario ve su agenda y comparte sus horarios libres; sus servicios, ocupación y comisión salen en el reporte de Personal
- [x] **Reglas de cobro** – El negocio elige qué métodos de pago acepta y si usa propinas, descuentos y cortesías; cobro compacto para celular
- [x] **Comparar periodos y fechas especiales** – Reportes frente al periodo anterior, el mismo del año pasado u otras fechas; atajos de Navidad, Año Nuevo, Día de la Madre y del Padre y Fiestas Patrias; lo que subió y bajó, qué preparar y proyección al cierre del mes
- [x] **Carta digital con QR** – Página pública con la carta (automática, sin fotos, estilo claro u oscuro, menú de hoy, tamaños en tabla) o el PDF del negocio; hoja de QR para las mesas
- [x] **Ubicación del delivery** – El enlace de ubicación que manda el cliente por WhatsApp (Google Maps, Waze) queda en el pedido: botón de ubicación exacta, QR en la hoja del repartidor y mensaje listo para mandarle
- [x] **Gimnasios** – Planes trimestral, semestral, anual, pase diario y paquete de clases; control de ingreso en la puerta (DNI o QR del carné, verde/amarillo/rojo, clases que quedan, dejar pasar con motivo); congelar la membresía; subir el precio de un plan a los inscritos con aviso por WhatsApp
- [x] **Cambiar precios en bloque** – Por categoría, proveedor o nombre: %, soles o % sobre el costo, con redondeo; ver cómo queda, aplicar a los elegidos y deshacer. Al comprar más caro, sugiere el precio que mantiene la ganancia
- [x] **Planes por negocio** – Básico, Medio o Total según el tipo de negocio: el administrador principal lo elige y enciende o apaga módulos y funciones de golpe, sin borrar nada; el cliente ve lo que su plan no trae con candado («Disponible en el plan…»); límite de usuarios opcional
- [x] **Pedidos y órdenes de servicio** – Para pastelerías, confecciones, talleres, servicio técnico y lavanderías: lo que se encarga con fecha de entrega y adelanto (entra a la caja), estados Recibido / En proceso / Listo, aviso por WhatsApp, comprobante de recepción en ticket u hoja A4, y al entregar se cobra solo lo que falta. Rubros nuevos: panadería/pastelería y taller/servicio técnico/lavandería
- [x] **Documentos A4 (PDF)** – Una plantilla común para hojas A4 con logo, RUC y pie (quién la generó y cuándo): cierre de caja con firmas, estado de cuenta del cliente, reporte del periodo, Dinero del día, registro de compras y por pagar, planilla y constancia de pago al personal, inventario valorizado y comprobante de recepción. Se imprimen o se guardan como PDF desde el navegador, y si el servidor tiene weasyprint se descargan en PDF
- [x] **Cotizaciones** – Presupuestos con «válida hasta», WhatsApp y hoja A4; se venden o pasan a pedido; vigentes, vencidas, vendidas y rechazadas
- [x] **Boleta o factura por adelanto** – Opcional (apagado): cada adelanto con su comprobante, la entrega descuenta lo facturado (anticipos) y nota de crédito al anular; cancelar con saldo a favor y fiar el resto al entregar
- [x] **IGV del periodo y adelantos por entregar** – Tarjetas en Reportes (y en Excel y la hoja A4) para conversar con el contador
- [x] **Etiquetas con código de barras** – Códigos internos EAN-13 (prefijo 20) para lo que no tiene, e impresión en hoja A4 (3 × 8) o rollo 50 × 25 / 40 × 30 mm
- [x] **Lotes y vencimiento** – Función apagada: lote y vencimiento en cada ingreso, sale primero lo que vence antes, aviso de vencidos y por vencer, dar de baja
- [x] **Paquetes de sesiones** – Plan de pago único con N sesiones de un servicio: la cita se paga «con su paquete» sin pasar por caja, o «Registrar sesión» en la cuenta
- [x] **Reservas y citas por internet** – Función apagada: página pública sin usuario (enlace y QR) para pedir cita con horas libres reales o reservar mesa; llega «Por confirmar»; freno por conexión y campo trampa
- [x] **Clientes que no volvieron** – Los que venían y hace 30, 60, 90 días o 6 meses no vienen (compras, citas, ingresos, pedidos y reservas), con invitación por WhatsApp
- [x] **Buscador de clientes** – En citas, reservas, pedidos/órdenes/cotizaciones y delivery salen los parecidos mientras se escribe el nombre o el celular (registrados y quienes ya vinieron), y al elegir se llenan nombre, celular y dirección; Vender e Inscribir también buscan por celular
- [x] **Reportes separados** – Reportes es una lista: cada reporte (comparación, días y horas, productos, gastos y ganancia, compras, personal, mesas y delivery, inventario, clientes, control, IGV) abre en su página con el mismo periodo y su propio Excel
- [x] **Gastos fijos y variables** – Cada gasto con su tipo (alquiler, luz, gas, insumos…), editable y clasificado en fijo o variable; la ganancia real paso a paso (vendido − costo − variables − fijos)
- [x] **Almacenes y ubicaciones** – Función apagada: almacenes con sus secciones; cada producto marca dónde está (puede ser en varios), filtro en Productos y ubicación en Vender, la ficha y el Excel; el stock sigue siendo uno
- [x] **Enviar a caja (nota de pedido)** – Función apagada: la vendedora arma la venta sin caja y la envía con un número del día (P-012, papelito con código de barras); la cajera la busca o la lee con el lector, la cobra como siempre y la venta queda con quién atendió
- [x] **Toma de inventario** – Varias personas cuentan a la vez desde el celular (con lector), se sigue vendiendo mientras tanto; se revisan faltantes y sobrantes al costo y se aplica de una vez, con hoja A4 para firmar
- [x] **Productos sin movimiento, kardex A4 y margen** – Lo que tiene stock y no se vende (dinero parado), el kardex de un producto en hoja A4 y el margen de cada producto con aviso de los de margen bajo
- [x] **Fichas sin pisar** – Si dos personas editan el mismo producto, cliente o proveedor, la segunda ve qué cambió antes de guardar
- [x] **Menú ordenado y pantallas** – Productos e Inventario por separado, Precios con pestañas y precios de adicionales en bloque; botones fijos abajo en el celular; la promo se ve en la mesa; «Atendió» al cobrar un servicio sin cita
- [x] **Pago por entrega e ingresos por hora** – Repartidores con sueldo, pago por entrega o ambos en Pagos al personal; gimnasios con los ingresos de socios por hora
- [x] **Costo por receta y producción** – Funciones apagadas: insumos y receta de cada producto (el gas por plato con fracciones), costo que se recalcula solo cuando sube un insumo y aviso de margen bajo; producción del día que suma lo producido y saca los insumos; receta propia por tamaño (copiar de otro tamaño) y grupo Producción en el menú
- [x] **Bienes del negocio** – Función apagada: máquinas, equipos y muebles con lo que valen hoy (suman al capital), cómo se pagaron (su compra no es gasto), mantenimiento cada cierto tiempo con aviso en el Inicio y gastos ligados a cada equipo, baja y venta
- [x] **Cumpleaños, devolución a proveedor y comisión del POS** – Cumpleaños en la ficha con aviso y saludo por WhatsApp; devolver mercadería al proveedor (sale del stock, se descuenta de la deuda o vuelve el dinero); el % del POS o del banco como gasto variable; funciones agrupadas
- [x] **Punto de equilibrio** – En Gastos y ganancia: cuánto vender en el periodo y por día para cubrir los gastos fijos
- [x] **Recordar citas** – Las citas de mañana con su botón de WhatsApp y el mensaje listo (sin API de pago); queda marcada como recordada
- [x] **Demos completas y guías por negocio** – Cada demo trae el plan Total de su negocio con datos de cada función; 8 guías para empezar en docs/guias
- [x] **Finanzas** – En Reportes: ganancia mes a mes de 12 meses frente al año pasado, lo que sacó el dueño, el dinero que entró y salió, los próximos 30 días semana por semana, cuánto vale el negocio hoy y los puntos críticos, con gráficas
- [x] **Venta por peso con balanza y temporadas** – Funciones apagadas: Vender lee la etiqueta de la balanza (peso o precio) y entra el producto con su peso; temporadas o colecciones para filtrar, liquidar con el cambio de precios y ver cuánto se vendió y cuánto queda
- [x] **Ficha clínica, clases con cupo y garantías** – Funciones apagadas: alergias, antecedentes y notas por atención (con permiso propio); clases con días, hora, cupo y asistencia; días de garantía en las órdenes y orden de garantía sin cobro
- [x] **Metas, clientes y antigüedad de deudas** – Meta de ventas del mes con lo que falta por día; ingresos que suman las cuotas cobradas; mejores clientes, nuevos y los que volvieron; deudas por antigüedad (0–30, 31–60, 61–90, +90 días) de clientes y proveedores; desde los reportes se abren las ventas de un día, una categoría, un cliente o una persona
- [x] **Controles del dinero (revisión QA)** – Devolver o anular una venta al fiado respeta lo que se debe y lo pagado; límite general de fiado; un cajón, un turno; no sale de caja más efectivo del que hay; cierre ciego también en Ventas; sueldo hasta el último día de quien se va; precios especiales en cuotas y pedidos con permiso y bitácora; servicios «ya cobrados» con motivo y supervisor
- [x] **Rastro y bloqueos (revisión QA, 2.ª parte)** – Bitácora de contraseñas, sueldos, moras, platos quitados y precios importados; anular una compra devuelve el costo; plato quitado ya preparado sale del stock; horario de reservas por internet; DNI incompleto no se emite; impresión solo de lo que uno puede ver
- [x] **Boleta de las cuotas** – Al cobrar una mensualidad: recibo, boleta o factura; nota de crédito al anular; entra al reporte de IGV y al Excel del contador
- [x] **IGV por producto y velocidad** – Productos exonerados o inafectos en la misma boleta; bolsas con ICBPER; tasa reducida de restaurantes y hoteles MYPE por año; comisión guardada en cada venta; reporte Personal y ajustes más rápidos
- [ ] Despliegue con HTTPS

## Ver el sistema con datos de ejemplo

Doble clic en `demo.bat` (bodega) o, en una ventana de comandos, `demo.bat pel` (TIE tienda, RES restaurante, ROP ropa, LIB librería, PEL peluquería, ACA academia o gimnasio, PAN panadería, TAL taller). Cada negocio tiene su propia base (`db_demo_pel.sqlite3`…), así que cambiar de negocio no borra las demás; `demo.bat pel nuevo` la vuelve a generar con las fechas de hoy. Funciona como las demos de Render (modo demo: la pantalla de ingreso muestra los usuarios de prueba). **Tu base real (`db.sqlite3`) no se toca.**

Usuarios (clave `demo1234`): `admin` (administrador principal: módulos y funciones; en Render su clave es la de `DEMO_CLAVE_ADMIN`), `gerente` (Administración), `cajero`, `vendedor`.
Para regenerar los datos de un negocio con las fechas de hoy: `demo.bat pel nuevo`.
