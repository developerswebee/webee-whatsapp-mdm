# Avisos WhatsApp a clientes Mondo di Moto

Automatización aparte del sistema de Webëë. Solo **lee** la base de datos y no toca el backend ni el backoffice.

Calendario, plantillas y reglas: ver `avisos.py`. Los textos aprobados están en `../plantillas.md`.

## Puesta en marcha (en orden)

1. Pasar el repo `developerswebee/webee-whatsapp-mdm` a **privado**. El workflow no corre si el repo es público.
2. ✅ HECHO el 7/12/2026: usuario MySQL `avisos_mdm`, con SELECT solo sobre `users`, `user_subscriptions`, `plans` y `express_appointments` (instancia `webee-416822:us-central1:webeedatabase`, base `webee`).
   - La conexión va por Cloud SQL Auth Proxy con la cuenta de servicio `avisos-mdm`, que solo tiene el rol Cloud SQL Client. No se abrió ninguna red.
   - Solo se avisa a clientes del plan `MONDO_GO_3`; los de `MONDO_PRO_12` quedan afuera.
3. Coexistencia aprobada por Meta y número conectado: con eso se obtiene el `WA_PHONE_ID` del 55 3374 2720.
4. Crear las 5 plantillas (categoría **Utilidad**, idioma **es_MX**) con los nombres de `avisos.py` y esperar a que Meta las apruebe.
5. Crear un usuario del sistema con permiso `whatsapp_business_messaging` sobre la cuenta de WhatsApp y generar su token: va en `WA_TOKEN`.
6. Cargar en el repo, en Settings → Secrets and variables → Actions:
   - Secrets:
     - `GCP_SA_KEY`: el contenido completo del .json de la llave de la cuenta de servicio.
     - `DB_USER` = avisos_mdm
     - `DB_PASSWORD`
     - `DB_NAME` = webee
     - `WA_TOKEN`
   - Variables: `SHEET_ID` = 1kuBNHjHqed1Deu5tJ0c_BAhIO-NLyn1ZpNj0z4Czmh0 (planilla "Avisos WhatsApp MDM - registro de mensajes" en el Drive de developers.webee, compartida con avisos-mdm como editora), `WA_PHONE_ID`, `DB_TZ` (zona de `created_at`; por defecto UTC) y `MODO`.
7. Primero correr a mano (Actions → Run workflow) en modo `prueba`: lista lo que mandaría sin mandar nada.
8. Después correr en modo `envio` con `solo_a` = un número propio.
9. Por último, poner la variable `MODO` = `envio`. Desde ahí corre solo todos los días a las 11:00 de CDMX.

## Costo estimado
Cerca de 6 mensajes de utilidad por cliente, de $0.16 MXN cada uno: unos $0.94 por cliente.
Para quien ya agendó el servicio son menos, porque se saltean los avisos de los días 23 y 27.
