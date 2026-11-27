# Monitor de ventas por atender · Mercado Libre

Revisa cada 4 horas las ventas pagadas de tu cuenta y avisa por **SMS** a los celulares que elijas cuando hay una venta o un envío sin atender. Corre en un celular Android con Termux; no requiere servidor ni app publicada en tiendas.

Flujo: un celular autoriza la cuenta una sola vez, consulta la API cada 4 horas y manda el SMS a los otros números. Los demás celulares no necesitan credenciales.

## 1. Requisitos en Mercado Libre

1. Cuenta de vendedor **titular** (no colaborador/operador) con datos validados.
2. Si nunca creaste una aplicación, llena el formulario de solicitud que indica la documentación; el plazo es de hasta 10 días y no garantiza aprobación. El formulario pide:
   - **Redirect URL**: la del paso 2.
   - **Demo link**: `https://poes-max.github.io/MLMex-monitor/` (página de presentación publicada desde `docs/index.html`).
   - Descripción del uso: herramienta interna de una sola cuenta, solo lectura, que consulta cada 4 horas y envía SMS propios.
3. En el DevCenter, al crear la aplicación:
   - Nombre corto, descripción (máx. 150 caracteres) y logo PNG de hasta 1 MB.
   - **Redirect URL** en HTTPS (ver paso 2).
   - Permisos de **Venta y envío** en lectura y `offline_access`.
   - Guarda el **App ID** y el **Client Secret**.

Documentación: [Crea una aplicación](https://developers.mercadolibre.com.mx/es_mx/crea-una-aplicacion-en-mercado-libre-es) · [Autenticación y autorización](https://developers.mercadolibre.com.mx/es_mx/autenticacion-y-autorizacion).

## 2. URL de redirección (no es una app móvil)

Ese campo solo indica a qué página vuelve el navegador después de autorizar tu cuenta. Debe ser **HTTPS, estática y pública**.

**Ya está publicada en GitHub Pages**, desde `docs/` de este repositorio:

```
https://poes-max.github.io/MLMex-monitor/callback.html
```

Pega esa URL exacta en el formulario de Mercado Libre y en `ML_REDIRECT_URI` del `.env`. No puede tener parámetros ni variaciones, o la autorización falla con "La aplicación no puede conectarse a tu cuenta".

La página muestra el `code` con botón para copiarlo y un botón **Continuar en este celular** que lo envía solo al monitor en `127.0.0.1:8765`.

Si necesitas republicarla: repo `poes-max/MLMex-monitor` → Settings → Pages → *Deploy from a branch* → `main` / `/docs`. Para cambiar de host basta subir el contenido de `docs/` a Cloudflare Pages o Netlify (arrastrar la carpeta) y actualizar `ML_REDIRECT_URI`.

## 3. Instalar en el celular que revisará las ventas

1. Instala **Termux** y **Termux:API** desde F-Droid (la versión de Play Store está descontinuada).
2. Dentro de Termux:

   ```bash
   pkg update && pkg install python termux-api git
   git clone https://github.com/poes-max/MLMex-monitor.git monitor
   cd monitor
   cp .env.example .env
   ```

3. Edita `.env` con `nano .env` y completa `ML_CLIENT_ID`, `ML_CLIENT_SECRET`, `ML_REDIRECT_URI` y `SMS_RECIPIENTS`.
4. Desactiva la optimización de batería para Termux y Termux:API en los ajustes de Android, y ejecuta `termux-wake-lock` para que el proceso no se suspenda.

## 4. Autorizar y probar

```bash
python app.py
```

Abre `http://127.0.0.1:8765` en el navegador del mismo celular:

1. **Abrir autorización** → inicia sesión con la cuenta principal del vendedor y acepta los permisos.
2. El navegador vuelve a la página de callback: toca **Continuar en este celular** y el monitor completa el proceso solo. Si lo abres en otra computadora, copia el `code` y pégalo en el campo del monitor.
3. En la primera ejecución de SMS, Android pedirá permiso para enviar mensajes.
4. Usa **Enviar aviso de prueba** y después **Revisar ahora**.

Los tokens se guardan en `tokens.json` y se renuevan automáticamente, así que no hay que autorizar de nuevo en cada inicio.

## 5. Cuándo avisa

Una venta está "por atender" cuando la orden está `paid` y su envío sigue en `pending`, `handling` o `ready_to_ship`. Si la orden no tiene envío asociado también se avisa. Al pasar a `shipped` deja de avisar.

- La primera revisión registra las órdenes existentes sin enviar SMS; desde la siguiente se avisa de lo que siga pendiente.
- Se manda **un solo SMS** agrupando los pendientes nuevos.
- Si una venta sigue pendiente, se recuerda cada `REMIND_HOURS` (24 por defecto). Con `REMIND_HOURS=0` se desactiva el recordatorio.
- `POLL_INTERVAL_SECONDS=14400` equivale a 4 horas.

## 6. WhatsApp

No existe envío automático oficial de WhatsApp sin la API de WhatsApp Business: requiere cuenta de Meta Business, un número dedicado, plantillas aprobadas y costo por mensaje. Por eso el canal automático es SMS. Como alternativa manual, se puede abrir `https://wa.me/<numero>?text=<mensaje>` y tocar Enviar, pero eso ya no es automático.

## 7. Problemas frecuentes

| Error | Causa probable |
|---|---|
| `invalid_grant` | Código ya usado o vencido, redirect distinto al registrado, cuenta colaboradora o tokens renovados desde otro proceso. Un solo proceso debe usar el refresh token. |
| `invalid_client` | App ID o Client Secret incorrectos. |
| 403 | Faltan permisos funcionales en la app o la IP está bloqueada. |
| No llega el SMS | Falta `termux-sms-send`, permiso de SMS denegado, o el plan no incluye mensajes. |
| El proceso se detiene | Batería optimizada, `termux-wake-lock` desactivado o el celular se reinició. |

Pruebas: `python -m unittest -v test_app.py`. Para probar en PC sin SMS usa `NOTIFY_CHANNEL=console`.

