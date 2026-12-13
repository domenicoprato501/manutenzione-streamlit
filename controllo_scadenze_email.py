import os
import json
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from collections import defaultdict
from datetime import datetime, date
import firebase_admin
from firebase_admin import credentials, firestore

# ==========================================
# CONFIGURAZIONE SMTP & FIREBASE
# ==========================================
SMTP_SERVER = os.environ.get("SMTP_SERVER", "smtp.gmail.com")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "465"))
SMTP_USER = os.environ.get("SMTP_USER", "tua_email@gmail.com")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "password_app_16_caratteri")

FIREBASE_CREDS_JSON = os.environ.get("FIREBASE_CREDENTIALS")  # JSON string oppure percorso file
GIORNI_AVVISO_RCA = 30
MESI_AVVISO_LEGALE = 1
INTERVALLO_GIORNI_NOTIFICA = 7

# ==========================================
# INIZIALIZZAZIONE FIREBASE
# ==========================================
if not firebase_admin._apps:
    if FIREBASE_CREDS_JSON and FIREBASE_CREDS_JSON.strip().startswith("{"):
        key_dict = json.loads(FIREBASE_CREDS_JSON)
        if "private_key" in key_dict:
            key_dict["private_key"] = key_dict["private_key"].replace("\\n", "\n")
        cred = credentials.Certificate(key_dict)
    else:
        cred_path = FIREBASE_CREDS_JSON or "serviceAccountKey.json"
        cred = credentials.Certificate(cred_path)
    firebase_admin.initialize_app(cred)

db = firestore.client()


# ==========================================
# CONTROLLO SCADENZE (1 MESE PRIMA)
# ==========================================
def verifica_mese_anno(data_str, mesi_avviso=1):
    if not data_str:
        return None
    try:
        parti = data_str.strip().split("/")
        if len(parti) == 2:
            mese, anno = int(parti[0]), int(parti[1])
        elif len(parti) == 3:
            mese, anno = int(parti[1]), int(parti[2])
        else:
            return None

        oggi = date.today()
        diff_mesi = (anno - oggi.year) * 12 + (mese - oggi.month)

        if diff_mesi < 0:
            return ("scaduta", f"🚨 SCADUTO ({data_str})")
        elif diff_mesi == 0:
            return ("in_scadenza", f"⚠️ SCADE QUESTO MESE ({data_str})")
        elif diff_mesi <= mesi_avviso:
            return ("in_scadenza", f"⚠️ SCADE TRA 1 MESE ({data_str})")
    except Exception:
        return None
    return None


def verifica_rca_giorno(data_str, giorni_avviso=30):
    if not data_str:
        return None
    try:
        scadenza = datetime.strptime(data_str.strip(), "%d/%m/%Y").date()
        giorni_residui = (scadenza - date.today()).days
        if giorni_residui < 0:
            return ("scaduta", f"🚨 SCADUTA ({data_str})")
        elif giorni_residui == 0:
            return ("in_scadenza", f"⚠️ SCADE OGGI ({data_str})")
        elif giorni_residui <= giorni_avviso:
            return ("in_scadenza", f"⚠️ TRA {giorni_residui} GG ({data_str})")
    except ValueError:
        return None
    return None


def puo_inviare_notifica(email_utente, oggi_date):
    doc_ref = db.collection("notifiche_stato").document(email_utente.strip().lower())
    snap = doc_ref.get()
    if not snap.exists:
        return True, doc_ref

    data = snap.to_dict() or {}
    ultimo_iso = data.get("ultimo_invio_iso")
    if not ultimo_iso:
        return True, doc_ref

    try:
        ultimo_data = date.fromisoformat(ultimo_iso)
        giorni_trascorsi = (oggi_date - ultimo_data).days
        return giorni_trascorsi >= INTERVALLO_GIORNI_NOTIFICA, doc_ref
    except ValueError:
        return True, doc_ref


def invia_email_avvisi(destinatario, lista_avvisi):
    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"⚠️ Avviso Scadenze Parco Auto ({len(lista_avvisi)} promemoria)"
    msg["From"] = f"Gestione Parco Auto <{SMTP_USER}>"
    msg["To"] = destinatario

    righe_txt = "\n".join(f"- {testo}" for _, testo in lista_avvisi)
    corpo_txt = (
        f"Ciao,\n\n"
        f"ecco le scadenze attive o entro 1 mese per i tuoi veicoli:\n\n"
        f"{righe_txt}\n\n"
        f"Accedi all'app Gestione Parco Auto per aggiornare i dati."
    )

    righe_html = ""
    for gravita, testo in lista_avvisi:
        colore_bg = "#fdecea" if gravita == "scaduta" else "#fff8e1"
        colore_bordo = "#d93025" if gravita == "scaduta" else "#f9ab00"
        righe_html += (
            f'<div style="background:{colore_bg}; border-left:4px solid {colore_bordo}; '
            f'padding:10px 14px; margin-bottom:8px; border-radius:4px;">{testo}</div>'
        )

    corpo_html = f"""
    <html>
      <body style="font-family: Arial, sans-serif; color: #222; line-height: 1.5;">
        <h2>🚗 Promemoria Scadenze Parco Auto</h2>
        <p>Ciao, ecco le scadenze da gestire per i tuoi veicoli (avviso attivo da 1 mese prima):</p>
        {righe_html}
        <p style="margin-top: 20px; font-size: 13px; color: #666;">
          Email inviata automaticamente (massimo 1 volta a settimana per scadenze attive).
        </p>
      </body>
    </html>
    """

    msg.attach(MIMEText(corpo_txt, "plain", "utf-8"))
    msg.attach(MIMEText(corpo_html, "html", "utf-8"))

    with smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT) as server:
        server.login(SMTP_USER, SMTP_PASSWORD)
        server.sendmail(SMTP_USER, destinatario, msg.as_string())


def controlla_e_invia_email():
    oggi_date = date.today()
    docs = db.collection("veicoli").stream()
    avvisi_per_utente = defaultdict(list)

    for doc in docs:
        v = doc.to_dict()
        if not v:
            continue

        email_utente = v.get("utente")
        if not email_utente or "@" not in email_utente:
            continue

        email_utente = email_utente.strip().lower()
        targa = v.get("targa", doc.id)
        modello = v.get("modello", "")
        nome = f"<b>{targa}</b> ({modello})" if modello else f"<b>{targa}</b>"

        rev = verifica_mese_anno(v.get("scadenza_revisione"), MESI_AVVISO_LEGALE)
        if rev:
            avvisi_per_utente[email_utente].append((rev[0], f"{nome} — Revisione: {rev[1]}"))

        bollo = verifica_mese_anno(v.get("scadenza_bollo"), MESI_AVVISO_LEGALE)
        if bollo:
            avvisi_per_utente[email_utente].append((bollo[0], f"{nome} — Bollo: {bollo[1]}"))

        rca = verifica_rca_giorno(v.get("scadenza_rca"), GIORNI_AVVISO_RCA)
        if rca:
            avvisi_per_utente[email_utente].append((rca[0], f"{nome} — RCA: {rca[1]}"))

        km_att = int(v.get("km_attuali", 0) or 0)
        km_tagl = int(v.get("km_ultimo_tagliando", 0) or 0)
        km_diff = km_att - km_tagl
        if km_diff >= 15000:
            avvisi_per_utente[email_utente].append(
                ("scaduta", f"{nome} — Tagliando consigliato (+{km_diff:,} Km)".replace(",", "."))
            )
        elif km_diff >= 12000:
            avvisi_per_utente[email_utente].append(
                ("in_scadenza", f"{nome} — Tagliando vicino ({km_diff:,} Km)".replace(",", "."))
            )

    if not avvisi_per_utente:
        print("Nessuna scadenza attiva oggi.")
        return

    for email_dest, avvisi in avvisi_per_utente.items():
        consentito, doc_ref = puo_inviare_notifica(email_dest, oggi_date)
        if not consentito:
            print(f"Notifica saltata per {email_dest}: già inviata negli ultimi {INTERVALLO_GIORNI_NOTIFICA} giorni.")
            continue

        try:
            invia_email_avvisi(email_dest, avvisi)
            doc_ref.set({
                "email": email_dest,
                "ultimo_invio_iso": oggi_date.isoformat(),
                "ultimo_invio_gg_mm_aaaa": oggi_date.strftime("%d/%m/%Y"),
                "numero_avvisi": len(avvisi),
            }, merge=True)
            print(f"Email inviata a {email_dest} ({len(avvisi)} avvisi).")
        except Exception as e:
            print(f"Errore invio email a {email_dest}: {e}")


if __name__ == "__main__":
    controlla_e_invia_email()
