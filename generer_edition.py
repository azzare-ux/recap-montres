"""
Génère un BROUILLON d'édition HTML avec l'API Gemini (palier gratuit).

Entrées : le brief de la semaine (ton prompt + les articles) et
modele_edition.html (ta dernière édition, utilisée comme modèle).
Sortie  : (nom_de_fichier, html, chiffres_a_verifier)

Variables d'environnement :
  GEMINI_API_KEY -> ta clé (secret GitHub)
  GEMINI_MODEL   -> optionnel, par défaut gemini-3.5-flash
"""

import os
import re
import time

import requests

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash")
TEMPLATE_FILE = "modele_edition.html"
FALLBACK_MODELS = ["gemini-3-flash-preview", "gemini-3.1-flash-lite"]  # modèles de secours
API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

FOOTER_SENTENCE = (
    "Édition préparée avec l'aide d'outils d'IA, puis relue et vérifiée par l'éditeur. "
    "Les chiffres et faits sont à recouper auprès des sources citées avant toute décision commerciale."
)

INSTRUCTIONS = """Tu es l'éditeur de « Récap horlogerie », un récap hebdomadaire pour des professionnels de la vente de montres.

MISSION : écris l'édition HTML complète de la semaine à partir des DONNÉES ci-dessous.

RÈGLES STRICTES :
- Reprends EXACTEMENT la structure, le CSS et le style du MODÈLE HTML fourni. Remplace seulement le contenu.
- N'utilise QUE les faits présents dans les articles fournis. N'invente aucun chiffre, prix, date ni citation.
- Chaque information importante renvoie à son article source avec le lien fourni.
- Aucune image venant d'autres sites. Pas de balise <img> vers l'extérieur.
- La marque affichée s'appelle « Récap horlogerie » (jamais « Cadran »).
- La balise <title> doit contenir exactement : Récap horlogerie — semaine {periode}
- Le pied de page contient cette phrase : {footer}
- Tout en français.
- Tout en haut du fichier, avant <!DOCTYPE html>, ajoute un commentaire HTML :
  <!-- CHIFFRES A VERIFIER : 1) ... (source : lien) 2) ... 3) ... -->
  avec les 3 chiffres les plus importants de l'édition et le lien où les vérifier.
- Dans le modèle, des marqueurs comme <!--BLOC_1--> remplacent le CSS, les scripts et les images intégrées.
  Recopie ces marqueurs TELS QUELS, au même endroit, sans les modifier ni les supprimer.
- Réponds UNIQUEMENT avec le fichier HTML, sans explication et sans ```.
"""


def _month_name(month):
    names = ["janvier", "fevrier", "mars", "avril", "mai", "juin", "juillet",
             "aout", "septembre", "octobre", "novembre", "decembre"]
    return names[month - 1]


def build_filename(start, last):
    """Ex : recap-horlogerie-semaine-24-30-novembre-2026.html"""
    if start.month == last.month:
        core = f"{start.day}-{last.day}-{_month_name(last.month)}-{last.year}"
    else:
        core = (f"{start.day}-{_month_name(start.month)}-"
                f"{last.day}-{_month_name(last.month)}-{last.year}")
    return f"recap-horlogerie-semaine-{core}.html"


def _read_template():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), TEMPLATE_FILE)
    with open(path, encoding="utf-8") as f:
        return f.read()


def _mask_template(html_text):
    """Remplace CSS, scripts et images intégrées par des marqueurs (réponse bien plus courte)."""
    blocks = []

    def keep(match):
        blocks.append(match.group(0))
        return f"<!--BLOC_{len(blocks)}-->" if match.group(0).startswith("<") else f"BLOCDATA{len(blocks)}END"

    masked = re.sub(r"<(style|script)\b[^>]*>.*?</\1>", keep, html_text, flags=re.S | re.I)
    masked = re.sub(r"data:[a-zA-Z0-9/+.-]+;base64,[A-Za-z0-9+/=]+", keep, masked)
    return masked, blocks


def _restore_blocks(html_text, blocks):
    for i, block in enumerate(blocks, start=1):
        marker = f"<!--BLOC_{i}-->"
        if marker in html_text:
            html_text = html_text.replace(marker, block, 1)
        elif f"BLOCDATA{i}END" in html_text:
            html_text = html_text.replace(f"BLOCDATA{i}END", block, 1)
        else:
            raise RuntimeError(f"Le marqueur {marker} a disparu du HTML généré.")
    return html_text


def _call_model(model, prompt):
    """Appelle un modèle. Réessaie 3 fois s'il est surchargé (429/500/503)."""
    url = API_URL.format(model=model)
    headers = {"x-goog-api-key": GEMINI_API_KEY, "Content-Type": "application/json"}
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": 32000},
    }
    if model.startswith("gemini-3"):
        body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": "low"}
    last_error = None
    for attempt in range(3):
        response = requests.post(url, headers=headers, json=body, timeout=240)
        if response.status_code in (429, 500, 503):
            last_error = f"HTTP {response.status_code}"
            time.sleep(20 * (attempt + 1))
            continue
        if response.status_code == 400 and "thinking" in response.text.lower() \
                and "thinkingConfig" in body["generationConfig"]:
            del body["generationConfig"]["thinkingConfig"]  # ce modèle ne le gère pas
            continue
        if response.status_code != 200:
            raise RuntimeError(f"Erreur Gemini HTTP {response.status_code} : {response.text[:300]}")
        data = response.json()
        candidate = (data.get("candidates") or [{}])[0]
        if candidate.get("finishReason") not in (None, "STOP"):
            raise RuntimeError(f"Gemini a arrêté la réponse : {candidate.get('finishReason')}")
        parts = candidate.get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts).strip()
        if not text:
            raise RuntimeError("Gemini a renvoyé une réponse vide.")
        return text
    raise RuntimeError(f"{model} indisponible ({last_error}).")


def _call_gemini(prompt):
    """Essaie le modèle principal, puis les modèles de secours."""
    errors = []
    for model in [GEMINI_MODEL] + FALLBACK_MODELS:
        try:
            return _call_model(model, prompt)
        except RuntimeError as exc:
            errors.append(str(exc))
    raise RuntimeError("Tous les modèles ont échoué : " + " | ".join(errors))


def generate_draft(brief, period_text, start, last):
    """Retourne (nom_de_fichier, html, chiffres_a_verifier)."""
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY manquant (secret GitHub).")

    masked_template, blocks = _mask_template(_read_template())
    prompt = (
        INSTRUCTIONS.format(periode=period_text, footer=FOOTER_SENTENCE)
        + "\n\n===== MODÈLE HTML =====\n" + masked_template
        + "\n\n===== DONNÉES DE LA SEMAINE =====\n" + brief
    )
    html_text = _call_gemini(prompt)

    # enlève d'éventuelles barrières ```html ... ```
    html_text = re.sub(r"^```(?:html)?\s*", "", html_text)
    html_text = re.sub(r"\s*```$", "", html_text)

    html_text = _restore_blocks(html_text, blocks)

    if "</html>" not in html_text.lower():
        raise RuntimeError("Le HTML généré semble incomplet (pas de </html>).")

    checks = ""
    match = re.search(r"<!--\s*CHIFFRES A VERIFIER\s*:(.*?)-->", html_text, re.S | re.I)
    if match:
        checks = re.sub(r"\s+", " ", match.group(1)).strip()

    return build_filename(start, last), html_text, checks
