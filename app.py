import streamlit as st
import pandas as pd
import requests
import json
import uuid
from datetime import datetime, date
import firebase_admin
from firebase_admin import credentials, firestore, auth as admin_auth

# ==========================================
# 0. CONFIGURAZIONE PAGINA
# ==========================================
st.set_page_config(page_title="Gestione Parco Auto Pro", layout="wide", page_icon="🚗")

# ==========================================
# 1. INIZIALIZZAZIONE FIREBASE ADMIN & AUTH
# ==========================================
if not firebase_admin._apps:
    try:
        firebase_secrets = st.secrets["firebase"]

        if "text_key" in firebase_secrets:
            key_dict = json.loads(firebase_secrets["text_key"])
        else:
            key_dict = dict(firebase_secrets)

        if "private_key" in key_dict:
            key_dict["private_key"] = key_dict["private_key"].replace("\\n", "\n")

        cred = credentials.Certificate(key_dict)
        firebase_admin.initialize_app(cred)

    except Exception as e:
        st.error(f"Errore durante l'inizializzazione di Firebase Admin: {e}")
        st.stop()

db = firestore.client()

# Recupero Firebase Web API Key
FIREBASE_API_KEY = None
try:
    if "api_key" in st.secrets["firebase"]:
        FIREBASE_API_KEY = st.secrets["firebase"]["api_key"]
    elif "text_key" in st.secrets["firebase"]:
        key_dict_temp = json.loads(st.secrets["firebase"]["text_key"])
        FIREBASE_API_KEY = key_dict_temp.get("api_key")
except Exception:
    FIREBASE_API_KEY = None


@st.cache_data(ttl=300)
def get_veicoli_cache(utente):
    query = db.collection("veicoli").where("utente", "==", utente).stream()
    dati = {}
    for doc in query:
        try:
            dict_v = doc.to_dict()
            if dict_v is None:
                continue
            targa_key = dict_v.get("targa", doc.id)
            dati[targa_key] = (doc.id, dict_v)
        except Exception as e:
            st.warning(f"Errore caricamento documento {doc.id}: {e}")
            continue
    return dati


@st.cache_data(ttl=300)
def get_ultimo_invio_email_cache(email_utente):
    if not email_utente:
        return None
    doc_ref = db.collection("notifiche_stato").document(email_utente.strip().lower()).get()
    if not doc_ref.exists:
        return None
    dati = doc_ref.to_dict() or {}
    return dati.get("ultimo_invio_gg_mm_aaaa") or dati.get("ultimo_invio_iso")


def svuota_cache_utente():
    get_veicoli_cache.clear()
    get_ultimo_invio_email_cache.clear()


# ==========================================
# 2. FUNZIONI UTILI & CALCOLO SCADENZE
# ==========================================
def login_con_firebase_rest(email, password):
    if not FIREBASE_API_KEY:
        raise Exception("Chiave 'api_key' non trovata nei secrets di Streamlit.")

    url = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={FIREBASE_API_KEY}"
    payload = {"email": email, "password": password, "returnSecureToken": True}
    response = requests.post(url, json=payload, timeout=15)
    data = response.json()

    if "error" in data:
        msg = data["error"]["message"]
        if msg in ["EMAIL_NOT_FOUND", "INVALID_PASSWORD", "INVALID_LOGIN_CREDENTIALS"]:
            raise Exception("Credenziali errate. Verifica email/username e password.")
        elif msg == "USER_DISABLED":
            raise Exception("Account disabilitato.")
        else:
            raise Exception(msg)
    return data


def ottieni_email_da_identificatore(identificatore):
    identificatore = identificatore.strip().lower()
    if "@" in identificatore:
        return identificatore
    doc_ref = db.collection("utenti").document(identificatore).get()
    if doc_ref.exists:
        return doc_ref.to_dict().get("email")
    return None


def format_km(valore):
    try:
        return f"{int(valore):,}".replace(",", ".")
    except (ValueError, TypeError):
        return "0"


def valida_scadenza_mm_aaaa(data_str):
    if not data_str:
        return True, ""
    parti = data_str.strip().split("/")
    if len(parti) != 2:
        return False, "Usa il formato MM/AAAA (es. 10/2026)."
    try:
        mese, anno = int(parti[0]), int(parti[1])
        if not (1 <= mese <= 12) or not (1900 <= anno <= 2100):
            return False, "Mese (01-12) o anno non valido."
        return True, f"{mese:02d}/{anno}"
    except ValueError:
        return False, "Mese e anno devono essere numeri (es. 10/2026)."


def parse_data_rca(data_str):
    if not data_str:
        return None
    try:
        return datetime.strptime(str(data_str).strip(), "%d/%m/%Y").date()
    except ValueError:
        return None


def formatta_data_rca(attiva, data_val):
    if not attiva or data_val is None:
        return ""
    return data_val.strftime("%d/%m/%Y")


def verifica_stato_scadenza(data_str, mesi_avviso=1):
    if not data_str:
        return "non_impostata", "⚪ Non Impostata"
    try:
        parti = data_str.strip().split("/")
        if len(parti) == 2:
            mese, anno = int(parti[0]), int(parti[1])
        elif len(parti) == 3:
            mese, anno = int(parti[1]), int(parti[2])
        else:
            return "sconosciuta", f"❓ {data_str}"

        oggi = date.today()
        diff_mesi = (anno - oggi.year) * 12 + (mese - oggi.month)

        if diff_mesi < 0:
            return "scaduta", f"🚨 SCADUTO ({data_str})"
        elif diff_mesi == 0:
            return "in_scadenza", f"⚠️ SCADE QUESTO MESE ({data_str})"
        elif diff_mesi <= mesi_avviso:
            return "in_scadenza", f"⚠️ SCADE TRA 1 MESE ({data_str})"
        else:
            return "valida", f"✅ REGOLARE ({data_str})"
    except Exception:
        return "sconosciuta", f"ℹ️ {data_str}"


def verifica_stato_scadenza_giorno(data_str, giorni_avviso=30):
    if not data_str:
        return "non_impostata", "⚪ Non Impostata"
    scadenza = parse_data_rca(data_str)
    if scadenza is None:
        return "sconosciuta", f"❓ {data_str}"
    oggi = date.today()
    giorni_residui = (scadenza - oggi).days
    if giorni_residui < 0:
        return "scaduta", f"🚨 SCADUTA ({data_str})"
    elif giorni_residui <= giorni_avviso:
        return "in_scadenza", f"⚠️ TRA {giorni_residui} GG ({data_str})"
    else:
        return "valida", f"✅ REGOLARE ({data_str})"


def raccogli_avvisi_parco(dati_veicoli):
    """Restituisce una lista di avvisi urgenti o in scadenza su tutti i veicoli."""
    avvisi = []
    for targa_key, item_v in dati_veicoli.items():
        if not item_v:
            continue
        _, dict_v = item_v
        if not dict_v:
            continue

        targa = dict_v.get("targa", targa_key)
        modello = dict_v.get("modello", "")
        intestazione = f"**{targa}**" + (f" ({modello})" if modello else "")

        stato_rev, msg_rev = verifica_stato_scadenza(dict_v.get("scadenza_revisione"))
        if stato_rev in ["scaduta", "in_scadenza"]:
            avvisi.append((stato_rev, f"{intestazione} — Revisione: {msg_rev}"))

        stato_bollo, msg_bollo = verifica_stato_scadenza(dict_v.get("scadenza_bollo"))
        if stato_bollo in ["scaduta", "in_scadenza"]:
            avvisi.append((stato_bollo, f"{intestazione} — Bollo: {msg_bollo}"))

        stato_rca, msg_rca = verifica_stato_scadenza_giorno(dict_v.get("scadenza_rca"))
        if stato_rca in ["scaduta", "in_scadenza"]:
            avvisi.append((stato_rca, f"{intestazione} — RCA: {msg_rca}"))

        km_att = int(dict_v.get("km_attuali", 0) or 0)
        km_tagl = int(dict_v.get("km_ultimo_tagliando", 0) or 0)
        km_da_tagl = km_att - km_tagl
        if km_da_tagl >= 15000:
            avvisi.append(("scaduta", f"{intestazione} — Tagliando consigliato (+{format_km(km_da_tagl)} Km)"))
        elif km_da_tagl >= 12000:
            avvisi.append(("in_scadenza", f"{intestazione} — Tagliando vicino ({format_km(km_da_tagl)} Km)"))

    return avvisi


@st.dialog("⚠️ Avviso Scadenze & Manutenzione")
def mostra_dialog_avvisi(avvisi):
    st.write("Controlla le scadenze attive del tuo parco auto:")
    for gravita, testo in avvisi:
        if gravita == "scaduta":
            st.error(testo)
        else:
            st.warning(testo)

    if st.button("Ho capito, chiudi", use_container_width=True):
        st.rerun()


# ==========================================
# 3. FUNZIONI DI ANALISI
# ==========================================
def estrai_anno(data_str):
    if not data_str:
        return None
    parti = str(data_str).strip().split("/")
    if len(parti) >= 3:
        try:
            return int(parti[2])
        except ValueError:
            return None
    return None


def calcola_costo_annuale(storico, anno_corrente):
    if not storico:
        return 0.0
    costo_totale = 0.0
    for intervento in storico:
        if not intervento:
            continue
        if estrai_anno(intervento.get("data")) == anno_corrente:
            costo_totale += float(intervento.get("costo", 0) or 0)
    return costo_totale


def calcola_costi_per_categoria(storico, anno_corrente=None):
    costi = {}
    if not storico:
        return costi
    for intervento in storico:
        if not intervento:
            continue
        if anno_corrente is not None and estrai_anno(intervento.get("data")) != anno_corrente:
            continue
        categoria = intervento.get("categoria") or intervento.get("lavoro") or "Altro"
        costi[categoria] = costi.get(categoria, 0.0) + float(intervento.get("costo", 0) or 0)
    return costi


def conta_scadenze_attive(dati_veicoli):
    conteggio = 0
    for _, v in dati_veicoli.items():
        if not v:
            continue
        _, dict_v = v
        if not dict_v:
            continue
        try:
            stato_rev, _ = verifica_stato_scadenza(dict_v.get("scadenza_revisione"))
            stato_bollo, _ = verifica_stato_scadenza(dict_v.get("scadenza_bollo"))
            stato_rca, _ = verifica_stato_scadenza_giorno(dict_v.get("scadenza_rca"))
            if (
                stato_rev in ["scaduta", "in_scadenza"]
                or stato_bollo in ["scaduta", "in_scadenza"]
                or stato_rca in ["scaduta", "in_scadenza"]
            ):
                conteggio += 1
        except Exception:
            continue
    return conteggio


# ==========================================
# 4. STATO SESSIONE GENERALE
# ==========================================
if "autenticato" not in st.session_state:
    st.session_state.autenticato = False
if "utente_corrente" not in st.session_state:
    st.session_state.utente_corrente = None
if "username_corrente" not in st.session_state:
    st.session_state.username_corrente = None
if "avviso_scadenze_mostrato" not in st.session_state:
    st.session_state.avviso_scadenze_mostrato = False


def nuova_riga_ricambio():
    return {
        "uid": uuid.uuid4().hex[:8],
        "codice": "",
        "descrizione": "",
        "prezzo": 0.0,
    }


if "lista_ricambi_tmp" not in st.session_state or not st.session_state.lista_ricambi_tmp:
    st.session_state.lista_ricambi_tmp = [nuova_riga_ricambio()]


def sincronizza_ricambi_da_session_state():
    for r_item in st.session_state.lista_ricambi_tmp:
        uid = r_item["uid"]
        k_cod = f"dyn_cod_{uid}"
        k_desc = f"dyn_desc_{uid}"
        k_prz = f"dyn_prz_{uid}"
        if k_cod in st.session_state:
            r_item["codice"] = st.session_state[k_cod]
        if k_desc in st.session_state:
            r_item["descrizione"] = st.session_state[k_desc]
        if k_prz in st.session_state:
            r_item["prezzo"] = float(st.session_state[k_prz])


def aggiungi_riga_ricambio():
    sincronizza_ricambi_da_session_state()
    st.session_state.lista_ricambi_tmp.append(nuova_riga_ricambio())


def rimuovi_riga_ricambio(uid_da_rimuovere):
    sincronizza_ricambi_da_session_state()
    if len(st.session_state.lista_ricambi_tmp) > 1:
        st.session_state.lista_ricambi_tmp = [
            r for r in st.session_state.lista_ricambi_tmp if r["uid"] != uid_da_rimuovere
        ]


# ==========================================
# 5. ACCESSO / REGISTRAZIONE UTENTI
# ==========================================
if not st.session_state.autenticato:
    st.title("🚗 Gestione Parco Auto Personale")

    tab_login, tab_registrazione = st.tabs(["🔑 Accedi", "📝 Registrati"])

    with tab_login:
        st.subheader("Accedi ai tuoi veicoli")
        input_login = st.text_input("Email o Username", key="login_user").strip().lower()
        password_login = st.text_input("Password", type="password", key="login_pass").strip()

        if st.button("ACCEDI", use_container_width=True):
            if not input_login or not password_login:
                st.error("Compila tutti i campi.")
            else:
                try:
                    email_target = ottieni_email_da_identificatore(input_login)
                    if not email_target:
                        st.error("Username non trovato.")
                    else:
                        login_con_firebase_rest(email_target, password_login)

                        username_trovato = None
                        utenti = db.collection("utenti").where("email", "==", email_target).limit(1).get()
                        for doc in utenti:
                            username_trovato = doc.id

                        st.session_state.autenticato = True
                        st.session_state.utente_corrente = email_target
                        st.session_state.username_corrente = username_trovato or email_target
                        st.session_state.avviso_scadenze_mostrato = False
                        svuota_cache_utente()
                        st.success("Accesso eseguito!")
                        st.rerun()
                except Exception as e:
                    st.error(f"Errore di accesso: {e}")

    with tab_registrazione:
        st.subheader("Crea un account personale")
        username_reg = st.text_input("Username", key="reg_user").strip().lower()
        email_reg = st.text_input("Email", key="reg_email").strip().lower()
        password_reg = st.text_input("Password (min. 6 caratteri)", type="password", key="reg_pass").strip()

        if st.button("REGISTRATI", use_container_width=True):
            if not username_reg or not email_reg or not password_reg:
                st.error("Compila tutti i campi.")
            elif "@" in username_reg:
                st.error("Lo username non può contenere la '@'.")
            elif len(password_reg) < 6:
                st.error("La password deve contenere almeno 6 caratteri.")
            else:
                try:
                    if db.collection("utenti").document(username_reg).get().exists:
                        st.error("Username già occupato.")
                    else:
                        user = admin_auth.create_user(
                            email=email_reg, password=password_reg, display_name=username_reg
                        )
                        db.collection("utenti").document(username_reg).set({"email": email_reg, "uid": user.uid})
                        st.success("Registrazione completata! Puoi accedere.")
                except admin_auth.EmailAlreadyExistsError:
                    st.error("Email già registrata.")
                except Exception as e:
                    st.error(f"Errore durante la registrazione: {e}")

# ==========================================
# 6. DASHBOARD PERSONALIZZATA UTENTE
# ==========================================
else:
    dati_veicoli = get_veicoli_cache(st.session_state.utente_corrente)
    ultima_email = get_ultimo_invio_email_cache(st.session_state.utente_corrente)

    col_t, col_bell, col_out = st.columns([5, 1.3, 1.2])
    with col_t:
        st.title("🚗 Il Mio Parco Auto")
        if ultima_email:
            st.caption(f"📧 Ultimo avviso email inviato: **{ultima_email}** (max 1 volta ogni 7 giorni)")
        else:
            st.caption("📧 Nessun avviso email inviato finora.")
    with col_bell:
        st.write("")
        avvisi_attivi = raccogli_avvisi_parco(dati_veicoli)
        if st.button(f"🔔 Avvisi ({len(avvisi_attivi)})", use_container_width=True):
            if avvisi_attivi:
                mostra_dialog_avvisi(avvisi_attivi)
            else:
                st.toast("Nessuna scadenza urgente o imminente.")
    with col_out:
        st.write(f"👤 **{st.session_state.username_corrente}**")
        if st.button("🚪 Esci", use_container_width=True):
            st.session_state.autenticato = False
            st.session_state.utente_corrente = None
            st.session_state.username_corrente = None
            st.session_state.avviso_scadenze_mostrato = False
            svuota_cache_utente()
            st.rerun()

    if avvisi_attivi and not st.session_state.avviso_scadenze_mostrato:
        st.session_state.avviso_scadenze_mostrato = True
        mostra_dialog_avvisi(avvisi_attivi)

    if not dati_veicoli:
        st.info("Nessun veicolo associato al tuo account. Aggiungi la tua prima auto.")
        with st.form("form_primo_veicolo"):
            st.subheader("➕ Aggiungi Nuovo Veicolo")
            targa_new = st.text_input("Targa Auto").upper().strip()
            modello_new = st.text_input("Marca / Modello (es. Fiat Punto 1.3 Multijet)")
            km_new = st.number_input("Chilometri Attuali", min_value=0, step=500)
            scad_rev_new = st.text_input("Scadenza Revisione (MM/AAAA)", placeholder="es. 10/2026")
            scad_bollo_new = st.text_input("Scadenza Bollo (MM/AAAA)", placeholder="es. 12/2026")
            rca_attiva_new = st.checkbox("Imposta Scadenza RCA", value=True, key="chk_rca_first")
            scad_rca_new = st.date_input(
                "Scadenza RCA",
                value=date.today(),
                format="DD/MM/YYYY",
                key="dt_rca_first",
            )

            if st.form_submit_button("💾 Salva Veicolo"):
                ok_rev, rev_fmt = valida_scadenza_mm_aaaa(scad_rev_new)
                ok_bol, bol_fmt = valida_scadenza_mm_aaaa(scad_bollo_new)
                rca_fmt = formatta_data_rca(rca_attiva_new, scad_rca_new)
                if not targa_new:
                    st.error("Inserisci la targa del veicolo.")
                elif not ok_rev:
                    st.error(f"Revisione: {rev_fmt}")
                elif not ok_bol:
                    st.error(f"Bollo: {bol_fmt}")
                else:
                    doc_id = f"{st.session_state.username_corrente}_{targa_new}"
                    db.collection("veicoli").document(doc_id).set({
                        "utente": st.session_state.utente_corrente,
                        "username": st.session_state.username_corrente,
                        "targa": targa_new,
                        "modello": modello_new.strip(),
                        "km_attuali": km_new,
                        "scadenza_revisione": rev_fmt,
                        "scadenza_bollo": bol_fmt,
                        "scadenza_rca": rca_fmt,
                        "km_ultimo_tagliando": km_new,
                        "storico_interventi": [],
                    })
                    svuota_cache_utente()
                    st.success(f"Veicolo {targa_new} inserito con successo!")
                    st.rerun()

    else:
        anno_corrente = datetime.now().year
        st.header("📊 Panoramica Parco Auto")

        col1, col2, col3, col4 = st.columns(4)

        with col1:
            st.metric("Veicoli Totali", len(dati_veicoli))

        with col2:
            st.metric("Scadenze da Gestire", conta_scadenze_attive(dati_veicoli))

        with col3:
            costo_totale = 0.0
            for _, item_v in dati_veicoli.items():
                if not item_v:
                    continue
                _, v_dict = item_v
                if v_dict:
                    costo_totale += calcola_costo_annuale(v_dict.get("storico_interventi", []), anno_corrente)
            st.metric(f"Costi {anno_corrente}", f"{costo_totale:.2f} €")

        with col4:
            km_totali = 0
            for _, item_v in dati_veicoli.items():
                if not item_v:
                    continue
                _, v_dict = item_v
                if v_dict:
                    km_totali += v_dict.get("km_attuali", 0)
            st.metric("Km Totali Parco", f"{format_km(km_totali)} Km")

        st.divider()

        st.subheader(f"💰 Costi per Categoria ({anno_corrente})")
        tutti_storici = []
        for _, item_v in dati_veicoli.items():
            if not item_v:
                continue
            _, v_dict = item_v
            if v_dict and v_dict.get("storico_interventi"):
                tutti_storici.extend(v_dict["storico_interventi"])

        costi_cat = calcola_costi_per_categoria(tutti_storici, anno_corrente=anno_corrente)
        if costi_cat:
            df_costi = pd.DataFrame(list(costi_cat.items()), columns=["Categoria", "Costo (€)"])
            st.bar_chart(df_costi.set_index("Categoria"))
        else:
            st.info(f"Nessun dato sui costi registrato per il {anno_corrente}.")

        st.divider()

        st.header("🚘 Gestione Veicoli")

        targhe_valide = [
            t for t, item_v in dati_veicoli.items() if item_v is not None and item_v[1] is not None
        ]

        if not targhe_valide:
            st.error("Nessun veicolo valido trovato. Controlla il database.")
            st.stop()

        targa_selezionata = st.sidebar.selectbox("🚘 Seleziona Veicolo", targhe_valide)

        if targa_selezionata not in dati_veicoli:
            st.error(f"Veicolo '{targa_selezionata}' non valido. Seleziona un altro.")
            st.stop()

        doc_id_attuale, v = dati_veicoli[targa_selezionata]
        storico = list(v.get("storico_interventi") or [])
        modello = v.get("modello", "N/D")
        km_attuali = v.get("km_attuali", 0)

        with st.sidebar:
            st.divider()
            st.header(f"📌 {targa_selezionata}")
            st.caption(f"Modello: {modello}")

            nuovi_km = st.number_input("Aggiorna Km Attuali", min_value=0, value=int(km_attuali), step=100)
            if nuovi_km != km_attuali:
                if st.button("💾 Aggiorna Km"):
                    db.collection("veicoli").document(doc_id_attuale).update({"km_attuali": nuovi_km})
                    svuota_cache_utente()
                    st.success("Km aggiornati!")
                    st.rerun()

            st.divider()
            st.subheader("➕ Aggiungi altro Veicolo")
            with st.expander("Nuova Auto"):
                with st.form("form_altro_veicolo"):
                    t_new = st.text_input("Targa").upper().strip()
                    m_new = st.text_input("Modello")
                    k_new = st.number_input("Km", min_value=0, step=500)
                    r_attiva_new = st.checkbox("Imposta Scadenza RCA", value=True, key="chk_rca_side")
                    r_new = st.date_input("Scadenza RCA", value=date.today(), format="DD/MM/YYYY", key="dt_rca_side")
                    if st.form_submit_button("Aggiungi"):
                        rca_fmt = formatta_data_rca(r_attiva_new, r_new)
                        if not t_new:
                            st.error("Inserisci la targa.")
                        else:
                            id_new = f"{st.session_state.username_corrente}_{t_new}"
                            db.collection("veicoli").document(id_new).set({
                                "utente": st.session_state.utente_corrente,
                                "username": st.session_state.username_corrente,
                                "targa": t_new,
                                "modello": m_new.strip(),
                                "km_attuali": k_new,
                                "scadenza_revisione": "",
                                "scadenza_bollo": "",
                                "scadenza_rca": rca_fmt,
                                "km_ultimo_tagliando": k_new,
                                "storico_interventi": [],
                            })
                            svuota_cache_utente()
                            st.rerun()

            if storico:
                st.divider()
                st.subheader("📊 Esportazione")
                df_csv = pd.DataFrame(storico)
                st.download_button(
                    label="📥 Scarica Report CSV",
                    data=df_csv.to_csv(index=False).encode("utf-8"),
                    file_name=f"storico_{targa_selezionata}.csv",
                    mime="text/csv",
                    use_container_width=True,
                )

        st.subheader("⚠️ Avvisi & Scadenze Veicolo")

        stato_rev, msg_rev = verifica_stato_scadenza(v.get("scadenza_revisione"))
        stato_bollo, msg_bollo = verifica_stato_scadenza(v.get("scadenza_bollo"))
        stato_rca, msg_rca = verifica_stato_scadenza_giorno(v.get("scadenza_rca"))

        km_ultimo_tagl = v.get("km_ultimo_tagliando", 0)
        km_da_tagliando = km_attuali - km_ultimo_tagl

        c_rev, c_bollo, c_rca, c_tagl = st.columns(4)

        with c_rev:
            st.metric("Revisione Ministeriale", v.get("scadenza_revisione") or "N/D")
            if stato_rev == "scaduta":
                st.error(msg_rev)
            elif stato_rev == "in_scadenza":
                st.warning(msg_rev)
            else:
                st.success(msg_rev)

        with c_bollo:
            st.metric("Bollo Auto", v.get("scadenza_bollo") or "N/D")
            if stato_bollo == "scaduta":
                st.error(msg_bollo)
            elif stato_bollo == "in_scadenza":
                st.warning(msg_bollo)
            else:
                st.success(msg_bollo)

        with c_rca:
            st.metric("Assicurazione RCA", v.get("scadenza_rca") or "N/D")
            if stato_rca == "scaduta":
                st.error(msg_rca)
            elif stato_rca == "in_scadenza":
                st.warning(msg_rca)
            else:
                st.success(msg_rca)

        with c_tagl:
            st.metric("Km dall'ultimo Tagliando", f"{format_km(km_da_tagliando)} Km")
            if km_da_tagliando >= 15000:
                st.error(f"🚨 TAGLIANDO CONSIGLIATO (+{format_km(km_da_tagliando)} Km)")
            elif km_da_tagliando >= 12000:
                st.warning(f"⚠️ Tagliando Vicino ({format_km(km_da_tagliando)} Km)")
            else:
                st.success("✅ Tagliando OK")

        st.divider()

        st.subheader("🛠️ Registra Intervento Manutenzione")

        tab_rapida, tab_completa, tab_scadenze = st.tabs([
            "⚡ Manutenzione Rapida",
            "🛠️ Manutenzione Completa (con Ricambi)",
            "📅 Aggiorna Scadenze Legali",
        ])

        with tab_rapida:
            st.caption("Registrazione rapida di spesa e descrizione senza dettagli aggiuntivi.")
            with st.form("form_rapido"):
                c_r1, c_r2, c_r3 = st.columns([1, 1, 1])
                with c_r1:
                    data_r = st.date_input("Data Intervento", key="dt_r").strftime("%d/%m/%Y")
                    km_r = st.number_input("Km al momento", min_value=0, value=int(km_attuali), key="km_r")
                with c_r2:
                    lavoro_r = st.text_input("Descrizione lavoro veloce", placeholder="Es. Rabbocco liquido lavavetri", key="lab_r")
                    costo_r = st.number_input("Costo Totale (€)", min_value=0.0, format="%.2f", key="c_r")
                with c_r3:
                    st.write("")
                    st.write("")
                    btn_rapido = st.form_submit_button("⚡ SALVA RAPIDO", use_container_width=True)

                if btn_rapido:
                    if lavoro_r.strip():
                        nuovo_i = {
                            "tipo": "Rapida",
                            "data": data_r,
                            "km": km_r,
                            "categoria": "Generica / Rapida",
                            "lavoro": lavoro_r.strip(),
                            "costo": costo_r,
                            "officina": "-",
                            "ricambi": [],
                            "note": "",
                        }
                        storico.append(nuovo_i)
                        db.collection("veicoli").document(doc_id_attuale).update({
                            "storico_interventi": storico,
                            "km_attuali": max(km_r, km_attuali),
                        })
                        svuota_cache_utente()
                        st.success("Intervento rapido registrato!")
                        st.rerun()
                    else:
                        st.error("Inserisci la descrizione del lavoro.")

        with tab_completa:
            st.caption("Scheda dettagliata con officina, ricambi multipli (codice/descrizione/prezzo) e azzeramento tagliando.")
            CATEGORIE = [
                "Tagliando Completo",
                "Cambio Olio e Filtri",
                "Freni (Pasticche / Dischi)",
                "Cinghia di Distribuzione",
                "Pneumatici / Cambio Stagionale",
                "Batteria",
                "Revisione Ministeriale",
                "Ricarica Clima",
                "Riparazione Meccanica",
                "Altro",
            ]

            with st.form("form_completo"):
                ca, cb = st.columns(2)
                with ca:
                    data_c = st.date_input("Data Intervento", key="dt_c").strftime("%d/%m/%Y")
                    km_c = st.number_input("Chilometraggio", min_value=0, value=int(km_attuali), key="km_c")
                    categoria_c = st.selectbox("Categoria Intervento", CATEGORIE, key="cat_c")
                    officina_c = st.text_input("Officina / Meccanico", placeholder="Es. Garage Rossi SRL", key="off_c")

                with cb:
                    costo_c = st.number_input("Costo Totale Intervento (€)", min_value=0.0, format="%.2f", key="c_c")
                    note_c = st.text_area("Note e Dettagli Aggiuntivi", placeholder="Es. Sostituito olio 5W30 e filtro aria.", key="nt_c")
                    is_tagliando = st.checkbox(
                        "Segna come Tagliando Completo (Azzera i km dal prossimo tagliando)",
                        value=(categoria_c in ["Tagliando Completo", "Cambio Olio e Filtri"]),
                    )

                st.markdown("---")
                st.markdown("##### 🔩 Pezzi di Ricambio Utilizzati")

                for r_item in st.session_state.lista_ricambi_tmp:
                    uid = r_item["uid"]
                    c_cod, c_desc, c_prz, c_del = st.columns([3, 4, 3, 1])

                    c_cod.text_input(
                        "Codice Ricambio",
                        value=r_item["codice"],
                        placeholder="Es. BOSCH-0986479098",
                        key=f"dyn_cod_{uid}",
                    )
                    c_desc.text_input(
                        "Descrizione Ricambio",
                        value=r_item["descrizione"],
                        placeholder="Es. Dischi Freno Anteriori",
                        key=f"dyn_desc_{uid}",
                    )
                    c_prz.number_input(
                        "Prezzo (€)",
                        min_value=0.0,
                        value=float(r_item["prezzo"]),
                        format="%.2f",
                        key=f"dyn_prz_{uid}",
                    )

                    c_del.write("")
                    c_del.write("")
                    c_del.form_submit_button(
                        "🗑️",
                        on_click=rimuovi_riga_ricambio,
                        args=(uid,),
                        key=f"dyn_del_{uid}",
                    )

                st.form_submit_button("➕ Aggiungi altro ricambio", on_click=aggiungi_riga_ricambio, key="btn_add_part")

                st.markdown("---")
                if st.form_submit_button("💾 SALVA SCHEDA COMPLETA", use_container_width=True, key="btn_save_complete"):
                    sincronizza_ricambi_da_session_state()
                    ricambi_validi = []
                    for r in st.session_state.lista_ricambi_tmp:
                        if r["codice"].strip() or r["descrizione"].strip() or r["prezzo"] > 0:
                            ricambi_validi.append({
                                "codice": r["codice"].strip(),
                                "descrizione": r["descrizione"].strip(),
                                "prezzo": float(r["prezzo"]),
                            })

                    nuovo_c = {
                        "tipo": "Completa",
                        "data": data_c,
                        "km": km_c,
                        "categoria": categoria_c,
                        "lavoro": categoria_c,
                        "costo": costo_c,
                        "officina": officina_c.strip(),
                        "ricambi": ricambi_validi,
                        "note": note_c.strip(),
                    }
                    storico.append(nuovo_c)

                    upd = {
                        "storico_interventi": storico,
                        "km_attuali": max(km_c, km_attuali),
                    }
                    if is_tagliando:
                        upd["km_ultimo_tagliando"] = km_c

                    db.collection("veicoli").document(doc_id_attuale).update(upd)
                    for r in st.session_state.lista_ricambi_tmp:
                        uid = r["uid"]
                        for pref in ("dyn_cod_", "dyn_desc_", "dyn_prz_"):
                            st.session_state.pop(f"{pref}{uid}", None)
                    st.session_state.lista_ricambi_tmp = [nuova_riga_ricambio()]
                    svuota_cache_utente()
                    st.success(f"Intervento completo '{categoria_c}' registrato con successo!")
                    st.rerun()

        with tab_scadenze:
            rca_corrente = parse_data_rca(v.get("scadenza_rca"))
            with st.form(f"form_aggiorna_scadenze_{doc_id_attuale}"):
                st.write("Modifica le date di scadenza legali per il veicolo:")
                c_s1, c_s2, c_s3 = st.columns(3)
                with c_s1:
                    nuova_rev = st.text_input("Nuova Scadenza Revisione (MM/AAAA)", value=v.get("scadenza_revisione", ""))
                with c_s2:
                    nuovo_bollo = st.text_input("Nuova Scadenza Bollo (MM/AAAA)", value=v.get("scadenza_bollo", ""))
                with c_s3:
                    nuova_rca_attiva = st.checkbox(
                        "Scadenza RCA impostata",
                        value=(rca_corrente is not None),
                        key=f"chk_rca_upd_{doc_id_attuale}",
                    )
                    nuova_rca_data = st.date_input(
                        "Nuova Scadenza RCA",
                        value=rca_corrente or date.today(),
                        format="DD/MM/YYYY",
                        key=f"dt_rca_upd_{doc_id_attuale}",
                    )

                if st.form_submit_button("💾 Salva Nuove Scadenze"):
                    ok_rev, rev_fmt = valida_scadenza_mm_aaaa(nuova_rev)
                    ok_bol, bol_fmt = valida_scadenza_mm_aaaa(nuovo_bollo)
                    rca_fmt = formatta_data_rca(nuova_rca_attiva, nuova_rca_data)
                    if not ok_rev:
                        st.error(f"Revisione: {rev_fmt}")
                    elif not ok_bol:
                        st.error(f"Bollo: {bol_fmt}")
                    else:
                        db.collection("veicoli").document(doc_id_attuale).update({
                            "scadenza_revisione": rev_fmt,
                            "scadenza_bollo": bol_fmt,
                            "scadenza_rca": rca_fmt,
                        })
                        svuota_cache_utente()
                        st.success("Scadenze aggiornate!")
                        st.rerun()

        st.divider()

        st.subheader("📜 STORICO INTERVENTI & RICAMBI")

        if not storico:
            st.info("Nessun intervento registrato per questa auto.")
        else:
            for idx, item in list(enumerate(storico))[::-1]:
                tipo_int = item.get("tipo", "Rapida")
                cat = item.get("categoria", item.get("lavoro", "Manutenzione"))
                costo = float(item.get("costo", 0.0) or 0.0)
                km_i = format_km(item.get("km", 0))
                dt = item.get("data", "N/D")
                off = item.get("officina", "")
                note = item.get("note", "")
                lavoro = item.get("lavoro", "")

                badg = "⚡ RAPIDA" if tipo_int == "Rapida" else "🛠️ COMPLETA"
                titolo_expander = f"[{badg}] {cat} | 🗓️ {dt} | 📍 {km_i} Km | 💶 {costo:.2f} €"

                with st.expander(titolo_expander):
                    st.write(f"**Lavoro Eseguito:** {lavoro}")
                    if off and off != "-":
                        st.write(f"**Officina:** {off}")

                    lista_ricambi = item.get("ricambi", [])
                    if not lista_ricambi:
                        c_ric = item.get("codice_ricambio", "")
                        d_ric = item.get("descrizione_ricambio", "")
                        p_ric = float(item.get("prezzo_ricambio", 0.0) or 0.0)
                        if c_ric or d_ric or p_ric > 0:
                            lista_ricambi = [{"codice": c_ric, "descrizione": d_ric, "prezzo": p_ric}]

                    if lista_ricambi:
                        st.markdown("---")
                        st.markdown("**🔩 Pezzi di Ricambio Utilizzati:**")
                        for r in lista_ricambi:
                            c_col1, c_col2, c_col3 = st.columns(3)
                            c_col1.write(f"🏷️ **Codice:** `{r.get('codice', '-') or '-'}`")
                            c_col2.write(f"📝 **Descrizione:** {r.get('descrizione', '-') or '-'}")
                            c_col3.write(f"💶 **Costo:** {float(r.get('prezzo', 0.0) or 0.0):.2f} €")

                    if note:
                        st.write(f"**Note/Dettagli:** {note}")

                    st.markdown("---")

                    btn_col1, btn_col2 = st.columns([1, 1])

                    if btn_col1.button("🗑️ Elimina Intervento", key=f"btn_del_hist_{idx}"):
                        storico.pop(idx)
                        db.collection("veicoli").document(doc_id_attuale).update({"storico_interventi": storico})
                        svuota_cache_utente()
                        st.success("Intervento eliminato con successo!")
                        st.rerun()

                    with btn_col2.popover("✏️ Modifica Intervento"):
                        with st.form(key=f"form_edit_{idx}"):
                            mod_data = st.text_input("Data (GG/MM/AAAA)", value=dt, key=f"e_dt_{idx}")
                            mod_km = st.number_input("Km", value=int(item.get("km", 0)), key=f"e_km_{idx}")
                            mod_lavoro = st.text_input("Descrizione / Lavoro", value=lavoro, key=f"e_lab_{idx}")
                            mod_costo = st.number_input("Costo (€)", value=float(costo), format="%.2f", key=f"e_cost_{idx}")
                            mod_officina = st.text_input("Officina", value=off, key=f"e_off_{idx}")
                            mod_note = st.text_area("Note", value=note, key=f"e_nt_{idx}")

                            if st.form_submit_button("💾 Salva Modifiche"):
                                storico[idx]["data"] = mod_data.strip()
                                storico[idx]["km"] = mod_km
                                storico[idx]["lavoro"] = mod_lavoro.strip()
                                storico[idx]["costo"] = mod_costo
                                storico[idx]["officina"] = mod_officina.strip()
                                storico[idx]["note"] = mod_note.strip()

                                db.collection("veicoli").document(doc_id_attuale).update({"storico_interventi": storico})
                                svuota_cache_utente()
                                st.success("Intervento aggiornato!")
                                st.rerun()
