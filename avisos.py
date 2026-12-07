"""
Avisos de WhatsApp para clientes Mondo di Moto (plan Go de regalo).

Corre una vez por día (GitHub Actions). Lee la base de Webëë en SOLO LECTURA,
calcula qué aviso le toca a cada cliente según los días desde el alta
y manda la plantilla de utilidad correspondiente con la Cloud API.

Calendario (día 0 = alta del cliente en el backoffice = user_subscriptions.created_at):
  0      mdm_bienvenida_plan            {{1}} nombre, {{2}} vence plan, {{3}} límite 1.er servicio
  23     mdm_servicio_garantia_aviso1   {{1}} nombre, {{2}} límite 1.er servicio (se saltea si ya agendó)
  27     mdm_servicio_garantia_aviso2   {{1}} nombre, {{2}} límite 1.er servicio (se saltea si ya agendó)
  80,87  mdm_plan_por_vencer            {{1}} nombre, {{2}} vence plan
  91     mdm_plan_vencido               {{1}} nombre, {{2}} vence plan

Fechas: límite 1.er servicio = alta + 1 mes; vencimiento del plan = alta + PLAN_DIAS.

Si un día no corrió (caída, feriado), el aviso se manda igual al día siguiente
dentro de una ventana de gracia, y nunca se manda dos veces: el registro de
enviados está en enviados.csv (repo privado).

Variables de entorno:
  DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_NAME   usuario MySQL de solo lectura
  DB_TZ          zona horaria en la que la base guarda created_at (default UTC)
  WA_TOKEN       token del usuario del sistema (whatsapp_business_messaging)
  WA_PHONE_ID    phone_number_id del 55 3374 2720 en la Cloud API
  MODO           "prueba" (default: no manda nada, solo lista) | "envio"
  SOLO_A         opcional: teléfono (formato 52XXXXXXXXXX); en modo envio manda solo a ese número
  SHEET_ID       opcional: id de la planilla de Google Sheets donde se registra cada mensaje
  GOOGLE_APPLICATION_CREDENTIALS  llave de la cuenta de servicio avisos-mdm (editora de la planilla)
  SOLO_DIAS      opcional: días del calendario a procesar, p. ej. "0" = solo bienvenidas
                 (la corrida cada 15 min de 8 a 21 h CDMX usa "0"; la de las 11 h procesa todo)
"""

import csv
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pymysql

CDMX = ZoneInfo("America/Mexico_City")
AQUI = Path(__file__).resolve().parent
REGISTRO = AQUI / "enviados.csv"
API = "https://graph.facebook.com/v25.0"
IDIOMA = "es_MX"
GRACIA_DIAS = 3  # si el aviso no salió el día exacto, se intenta hasta 3 días después

PLAN_DIAS = 90  # el plan Go dura 90 días: el día 91 ya está vencido
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]

# (día, plantilla, se_saltea_si_agendo, variables)
#   variables: "nombre", "servicio" (alta + 1 mes), "vence" (alta + PLAN_DIAS)
CALENDARIO = [
    (0, "mdm_bienvenida_plan", False, ["nombre", "vence", "servicio"]),
    (23, "mdm_servicio_garantia_aviso1", True, ["nombre", "servicio"]),
    (27, "mdm_servicio_garantia_aviso2", True, ["nombre", "servicio"]),
    (80, "mdm_plan_por_vencer", False, ["nombre", "vence"]),
    (87, "mdm_plan_por_vencer", False, ["nombre", "vence"]),
    (91, "mdm_plan_vencido", False, ["nombre", "vence"]),
]


def mas_un_mes(d):
    m = d.month % 12 + 1
    a = d.year + (1 if d.month == 12 else 0)
    for dia in (d.day, 30, 29, 28):
        try:
            return d.replace(year=a, month=m, day=dia)
        except ValueError:
            continue


def fecha_texto(d):
    return f"{d.day} de {MESES[d.month - 1]}"


def primer_nombre(nombre):
    n = (nombre or "").strip().split()
    return n[0].capitalize() if n else "cliente"

CONSULTA = """
SELECT u.id            AS user_id,
       u.name          AS nombre,
       u.last_name     AS apellido,
       u.phone         AS telefono,
       us.created_at   AS alta,
       EXISTS (
         SELECT 1 FROM express_appointments ea
          WHERE ea.user_id = u.id
            AND ea.created_at >= us.created_at
            AND ea.status <> 'cancelled'
       )               AS agendo
  FROM users u
  JOIN user_subscriptions us ON us.user_id = u.id
  JOIN plans p              ON p.id = us.plan_id
 WHERE p.id = 'MONDO_GO_3'   -- solo plan GO de regalo (existe también MONDO_PRO_12)
   AND us.created_at >= %s
"""


def normalizar_telefono(crudo):
    """Devuelve 52 + 10 dígitos, o None si no es un celular mexicano válido."""
    if not crudo:
        return None
    d = re.sub(r"\D", "", str(crudo))
    if d.startswith("521") and len(d) == 13:
        d = "52" + d[3:]
    if len(d) == 10:
        d = "52" + d
    if len(d) == 12 and d.startswith("52"):
        return d
    return None


def leer_registro():
    enviados = set()
    if REGISTRO.exists():
        with REGISTRO.open(newline="", encoding="utf-8") as f:
            for fila in csv.DictReader(f):
                enviados.add((fila["user_id"], fila["dia"]))
    return enviados


def anotar(user_id, dia, plantilla, telefono, resultado):
    nuevo = not REGISTRO.exists()
    with REGISTRO.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if nuevo:
            w.writerow(["fecha", "user_id", "dia", "plantilla", "telefono", "resultado"])
        w.writerow([datetime.now(CDMX).isoformat(timespec="seconds"), user_id, dia, plantilla,
                    telefono[:-4] + "****", resultado])


NOMBRE_AVISO = {
    0: "Bienvenida",
    23: "1.er aviso servicio de garantía",
    27: "2.º aviso servicio de garantía",
    80: "Plan por vencer (día 80)",
    87: "Plan por vencer (día 87)",
    91: "Plan vencido",
}
ENCABEZADO = ["Fecha y hora (CDMX)", "Cliente", "Teléfono", "Alta del plan", "Aviso",
              "Plantilla", "Resultado", "Detalle / id del mensaje"]


def registrar_en_planilla(filas):
    """Agrega una fila por mensaje a la planilla de Google Sheets (si SHEET_ID está configurado)."""
    sheet_id = os.environ.get("SHEET_ID")
    if not sheet_id or not filas:
        return
    try:
        from google.oauth2 import service_account
        from google.auth.transport.requests import AuthorizedSession
        cred = service_account.Credentials.from_service_account_file(
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"],
            scopes=["https://www.googleapis.com/auth/spreadsheets"])
        s = AuthorizedSession(cred)
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}/values"
        primera = s.get(f"{url}/A1:H1").json().get("values")
        if not primera:
            filas = [ENCABEZADO] + filas
        r = s.post(f"{url}/A1:H1:append", params={"valueInputOption": "RAW",
                   "insertDataOption": "INSERT_ROWS"}, json={"values": filas})
        r.raise_for_status()
    except Exception as e:  # el registro nunca frena el envío
        print(f"  AVISO: no se pudo escribir en la planilla: {e}")


def mandar(token, phone_id, telefono, plantilla, valores):
    cuerpo = {
        "messaging_product": "whatsapp",
        "to": telefono,
        "type": "template",
        "template": {
            "name": plantilla,
            "language": {"code": IDIOMA},
            "components": [{
                "type": "body",
                "parameters": [{"type": "text", "text": v} for v in valores],
            }],
        },
    }
    req = urllib.request.Request(
        f"{API}/{phone_id}/messages",
        data=json.dumps(cuerpo).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return True, json.loads(r.read())["messages"][0]["id"]
    except urllib.error.HTTPError as e:
        return False, e.read().decode(errors="replace")[:300]


def main():
    modo = os.environ.get("MODO", "prueba")
    solo_a = os.environ.get("SOLO_A")
    solo_dias = {int(d) for d in os.environ.get("SOLO_DIAS", "").split(",") if d.strip()}
    tz_db = ZoneInfo(os.environ.get("DB_TZ", "UTC"))
    hoy = datetime.now(CDMX).date()
    desde = datetime.combine(hoy - timedelta(days=91 + GRACIA_DIAS + 1), datetime.min.time())

    con = pymysql.connect(
        host=os.environ["DB_HOST"], port=int(os.environ.get("DB_PORT", "3306")),
        user=os.environ["DB_USER"], password=os.environ["DB_PASSWORD"],
        database=os.environ["DB_NAME"], cursorclass=pymysql.cursors.DictCursor,
        read_timeout=60, charset="utf8mb4",
    )
    with con, con.cursor() as cur:
        cur.execute("SET SESSION TRANSACTION READ ONLY")
        cur.execute(CONSULTA, (desde,))
        clientes = cur.fetchall()

    enviados = leer_registro()
    pendientes, salteados, invalidos = [], 0, 0
    planilla = []
    ahora = lambda: datetime.now(CDMX).strftime("%d/%m/%Y %H:%M")

    for c in clientes:
        alta = c["alta"]
        if alta.tzinfo is None:
            alta = alta.replace(tzinfo=tz_db)
        dia_alta = alta.astimezone(CDMX).date()
        dias = (hoy - dia_alta).days
        tel = normalizar_telefono(c["telefono"])
        cliente = f'{c["nombre"] or ""} {c.get("apellido") or ""}'.strip()
        datos = {
            "nombre": primer_nombre(c["nombre"]),
            "servicio": fecha_texto(mas_un_mes(dia_alta)),
            "vence": fecha_texto(dia_alta + timedelta(days=PLAN_DIAS)),
        }
        for dia, plantilla, saltear, variables in CALENDARIO:
            if solo_dias and dia not in solo_dias:
                continue
            if not (dia <= dias <= dia + GRACIA_DIAS):
                continue
            # no mandar un aviso viejo si ya corresponde el siguiente
            siguientes = [d for d, _, _, _ in CALENDARIO if d > dia]
            if siguientes and dias >= siguientes[0]:
                continue
            if (str(c["user_id"]), str(dia)) in enviados:
                continue
            if saltear and c["agendo"]:
                salteados += 1
                continue
            if not tel:
                invalidos += 1
                if modo == "envio" and not solo_a:
                    anotar(c["user_id"], dia, plantilla, "000000000000", "telefono_invalido")
                    planilla.append([ahora(), cliente, str(c["telefono"] or ""), dia_alta.strftime("%d/%m/%Y"),
                                     NOMBRE_AVISO[dia], plantilla, "No enviado", "Teléfono inválido"])
                continue
            pendientes.append((c["user_id"], dia, plantilla, tel, [datos[v] for v in variables],
                               cliente, dia_alta.strftime("%d/%m/%Y")))

    print(f"{hoy} | clientes MDM leídos: {len(clientes)} | a enviar: {len(pendientes)} "
          f"| salteados por cita: {salteados} | teléfono inválido: {invalidos}")
    resumen = {}
    for _, _, plantilla, *_ in pendientes:
        resumen[plantilla] = resumen.get(plantilla, 0) + 1
    for p, n in sorted(resumen.items()):
        print(f"  {p}: {n}")

    if modo != "envio":
        print("MODO prueba: no se envió nada.")
        return

    token, phone_id = os.environ["WA_TOKEN"], os.environ["WA_PHONE_ID"]
    errores = intentados = 0
    for user_id, dia, plantilla, tel, valores, cliente, alta_txt in pendientes:
        if solo_a and tel != solo_a:
            continue
        intentados += 1
        ok, detalle = mandar(token, phone_id, tel, plantilla, valores)
        anotar(user_id, dia, plantilla, tel, "ok" if ok else f"error: {detalle}")
        planilla.append([ahora(), cliente, "+" + tel, alta_txt, NOMBRE_AVISO[dia], plantilla,
                         "Enviado" if ok else "Error", detalle])
        if not ok:
            errores += 1
            print(f"  ERROR {plantilla} a ...{tel[-4:]}: {detalle}")
    registrar_en_planilla(planilla)
    print(f"Enviados OK: {intentados - errores} | errores: {errores}")
    if errores and errores == intentados:
        sys.exit(1)


if __name__ == "__main__":
    main()
