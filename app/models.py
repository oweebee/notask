import time
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from pydantic import field_validator
from sqlalchemy import JSON, Boolean, Column, String
from sqlmodel import Field, Relationship, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# `recur` (Note.recur / NoteItem.recur) : None = pas de récurrence.
# 0.9291 : format « <n><unité> », n de 1 à 30, unité h(eure) d(jour) w(semaine)
# m(ois) y(année) — ex. "3d" = tous les 3 jours. Anciennes valeurs toujours
# acceptées (pas de migration) : daily=1d, weekly=1w, monthly=1m, yearly=1y.
# Fin de série optionnelle « ~AAAA-MM-JJ » (voir recur_fin).
# Synchronisé avec analyserRecur() côté client (app.js).
RECUR_UNITES = ("h", "d", "w", "m", "y")
RECUR_MAX = 30
RECUR_ANCIENNES = {"daily": (1, "d"), "weekly": (1, "w"), "monthly": (1, "m"), "yearly": (1, "y")}


_RE_RECUR = __import__("re").compile(r"^([1-9]\d?)([hdwmy])(?:~(\d{4}-\d{2}-\d{2}))?$")


def analyser_recur(recur: Optional[str]) -> Optional[Tuple[int, str]]:
    """(n, unité) ou None si la valeur n'est pas une récurrence valide.
    0.9294 : suffixe optionnel « ~AAAA-MM-JJ » = fin de la série (incluse, date
    locale de l'utilisateur), ex. "1d~2027-01-07". Voir recur_fin()."""
    if not recur:
        return None
    if recur in RECUR_ANCIENNES:
        return RECUR_ANCIENNES[recur]
    m = _RE_RECUR.match(recur)
    if not m or int(m.group(1)) > RECUR_MAX:
        return None
    if m.group(3):
        try:
            date.fromisoformat(m.group(3))
        except ValueError:
            return None
    return int(m.group(1)), m.group(2)


def recur_fin(recur: Optional[str]) -> Optional[date]:
    """Date de fin de série (incluse), ou None = sans fin."""
    if analyser_recur(recur) is None or "~" not in recur:
        return None
    return date.fromisoformat(recur.split("~", 1)[1])


def occurrence_suivante(due_at: datetime, due_end_at: Optional[datetime], recur: str,
                        tz_name: Optional[str] = None, all_day: bool = False
                        ) -> Optional[Tuple[datetime, Optional[datetime]]]:
    """next_recurrence(), ou None si la série est terminée (occurrence suivante
    après la date de fin). C'est CETTE fonction que doivent appeler les chemins
    de cochage : None => la case reste cochée, comme une échéance normale."""
    nouveau = next_recurrence(due_at, due_end_at, recur, tz_name, all_day)
    fin = recur_fin(recur)
    if fin is not None:
        zone = None if all_day else _zone(tz_name)
        jour = nouveau[0].astimezone(zone).date() if zone else nouveau[0].date()
        if jour > fin:
            return None
    return nouveau


def _zone(tz_name: Optional[str]):
    """Fuseau de l'utilisateur, ou None si inconnu/indisponible.

    Ne lève jamais : un nom de fuseau farfelu (le client l'envoie tel que le
    navigateur le donne) ou une image sans base tzdata font simplement
    retomber l'appelant sur le calcul en UTC pur. Une reprogrammation décalée
    d'une heure vaut toujours mieux qu'une notask qu'on n'arrive plus à
    cocher."""
    if not tz_name:
        return None
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return None


def next_recurrence(
    due_at: datetime,
    due_end_at: Optional[datetime],
    recur: str,
    tz_name: Optional[str] = None,
    all_day: bool = False,
) -> Tuple[datetime, Optional[datetime]]:
    """Calcule la prochaine échéance d'une notask/ligne récurrente, appelée
    UNIQUEMENT au moment où elle vient d'être cochée terminée (jamais avant :
    la date affichée reste celle fixée par l'utilisateur tant que la tâche
    n'est pas accomplie). Conserve l'écart due_at -> due_end_at s'il existe,
    pour qu'une plage récurrente reste une plage de même durée.

    Le décalage se fait dans le FUSEAU DE L'UTILISATEUR quand il est connu
    (réglage "timezone", voir fuseau_utilisateur() dans routers/settings.py),
    et pas en UTC. Sinon « + 7 jours » veut dire « + 7 × 24 h », ce qui n'est
    pas la même chose qu'« une semaine plus tard à la même heure » de part et
    d'autre d'un changement d'heure : une notask hebdomadaire de 10h posée en
    mars réapparaissait à 11h une fois l'heure d'été passée (et à 9h après le
    retour à l'heure d'hiver). Le jour de la semaine, lui, était déjà correct.

    Deux cas gardent volontairement le calcul en UTC pur :
      - fuseau inconnu (aucun réglage envoyé, nom refusé par ZoneInfo) ;
      - échéance « journée complète », qui vaut minuit UTC PAR CONVENTION et
        non une heure réelle (voir NoteBase.all_day). La convertir en heure
        locale pour la décaler la ferait justement dériver d'une heure au
        passage d'un changement d'heure, c'est-à-dire casser la convention
        que tout le reste du code tient pour acquise.
    """

    analyse = analyser_recur(recur)
    if analyse is None:
        raise ValueError(f"Récurrence inconnue : {recur}")
    nb, unite = analyse

    def _plus_mois(dt: datetime, mois: int) -> datetime:
        # Même quantième N mois plus tard ; un 31 est ramené au dernier jour du
        # mois visé (31 janvier -> 28/29 février), et y reste ensuite (assumé).
        # Les années utilisent le même calcul (12 mois) : un 29 février tombe
        # ainsi au 28 les années non bissextiles.
        total = dt.month - 1 + mois
        annee, m = dt.year + total // 12, total % 12 + 1
        return dt.replace(year=annee, month=m, day=min(dt.day, monthrange(annee, m)[1]))

    def _decale(dt: datetime) -> datetime:
        if unite == "h":
            # Journée complète (minuit UTC par convention) : on avance en jours
            # entiers pour ne pas casser la convention — 24 h = 1 jour.
            return dt + (timedelta(days=max(1, -(-nb // 24))) if all_day else timedelta(hours=nb))
        if unite == "d":
            return dt + timedelta(days=nb)
        if unite == "w":
            return dt + timedelta(weeks=nb)
        if unite == "m":
            return _plus_mois(dt, nb)
        return _plus_mois(dt, 12 * nb)

    zone = None if all_day else _zone(tz_name)

    def _suivant(dt: Optional[datetime]) -> Optional[datetime]:
        if dt is None:
            return None
        dt = _due_at_utc(dt)
        if zone is None:
            return _decale(dt)
        # Aller-retour par l'heure locale : on décale l'heure au mur (10h
        # reste 10h), puis on revient en UTC avec le décalage horaire en
        # vigueur À LA NOUVELLE DATE, qui n'est pas forcément celui de la
        # date de départ. fold=0 : sur l'heure "en double" du retour à
        # l'heure d'hiver, on prend la première des deux, comme le font les
        # agendas usuels.
        local = dt.astimezone(zone)
        return _decale(local).replace(fold=0).astimezone(timezone.utc)

    return _suivant(due_at), _suivant(due_end_at)


def _due_at_utc(v: Optional[datetime]) -> Optional[datetime]:
    """Un `due_at` relu depuis SQLite ressort NAÏF (SQLite n'a aucun support
    natif des fuseaux horaires ; SQLAlchemy perd l'indicateur de fuseau au
    passage, même si la valeur numérique stockée est bien celle envoyée par
    le client — un ISO en UTC, voir partsToIso()/toISOString() dans app.js).
    Sans ce correctif, Pydantic sérialise ce datetime naïf SANS indicateur
    de fuseau ("2026-08-07T08:30:00", pas de Z/+00:00) ; or `new Date(...)`
    côté client interprète alors ce texte comme une heure LOCALE (pas UTC,
    règle du spec ECMAScript pour un ISO sans fuseau) — une échéance posée à
    10h30 (convertie en 08h30 UTC avant l'envoi) réapparaissait donc
    affichée à 08h30 après un rechargement, la conversion UTC->local étant
    appliquée une seconde fois par erreur. Ce correctif ne fait que
    RÉTABLIR l'étiquette UTC sur une valeur déjà numériquement correcte, il
    ne déplace jamais l'heure elle-même."""
    if v is not None and v.tzinfo is None:
        return v.replace(tzinfo=timezone.utc)
    return v


# ============================== Utilisateurs ==============================

class User(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    username: str = Field(index=True, unique=True, min_length=2, max_length=50)
    password_hash: str
    is_admin: bool = False
    is_active: bool = True
    must_change_password: bool = False
    # --- Chiffrement de bout en bout du contenu des notes (titre/description/
    # contenu/lignes de checklist) ; voir app.js. Le serveur ne stocke que
    # deux chaînes opaques, jamais la clé elle-même :
    #   - enc_salt : sel PBKDF2, dérive une clé de "déverrouillage" (KEK) à
    #     partir du mot de passe de connexion. Généré à l'inscription, ou à
    #     la volée à la prochaine connexion pour les comptes créés avant
    #     cette fonctionnalité (voir routers/auth.py login()).
    #   - wrapped_dek : la vraie clé qui chiffre les notes (DEK), générée
    #     aléatoirement une seule fois côté client puis stockée ici chiffrée
    #     ("enveloppée") par la KEK du moment. Changer son propre mot de
    #     passe ne fait que réenvelopper cette même DEK avec la nouvelle KEK
    #     (voir rewrapDekForNewPassword() dans app.js) — aucune note n'est
    #     donc perdue. Seule une réinitialisation par un administrateur (qui
    #     ne connaît pas l'ancien mot de passe) casse l'enveloppe : une
    #     nouvelle DEK est alors générée, et les notes déjà chiffrées avec
    #     l'ancienne restent définitivement illisibles.
    enc_salt: Optional[str] = Field(default=None, max_length=64)
    wrapped_dek: Optional[str] = Field(default=None, max_length=500)
    created_at: datetime = Field(default_factory=utcnow)
    # Préférences d'affichage suivies par le compte (0.9201), EN CLAIR :
    # simples bascules d'interface, aucun contenu de note.
    ui_gris: bool = False      # thème noir et blanc
    ui_compact: bool = False   # accueil : titre + icône + description seulement


class UiPrefsIn(SQLModel):
    ui_gris: Optional[bool] = None
    ui_compact: Optional[bool] = None


class UserPublic(SQLModel):
    id: int
    username: str
    is_admin: bool
    is_active: bool
    must_change_password: bool
    enc_salt: Optional[str] = None
    wrapped_dek: Optional[str] = None
    created_at: datetime
    ui_gris: bool = False
    ui_compact: bool = False


class EncKeyIn(SQLModel):
    """Clé de chiffrement des notes (DEK), déjà enveloppée côté client par
    la KEK dérivée du mot de passe — le serveur ne fait que la stocker
    telle quelle, sans jamais pouvoir la déchiffrer."""
    wrapped_dek: str = Field(max_length=500)


class UserCreate(SQLModel):
    username: str = Field(min_length=2, max_length=50)
    password: str = Field(min_length=8, max_length=200)
    is_admin: bool = False


class UserUpdate(SQLModel):
    password: Optional[str] = Field(default=None, min_length=8, max_length=200)
    is_admin: Optional[bool] = None
    is_active: Optional[bool] = None


class PasswordChange(SQLModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=200)


class LoginRequest(SQLModel):
    username: str
    password: str


class Token(SQLModel):
    access_token: str
    token_type: str = "bearer"
    user: UserPublic


# =============================== Réglages ===============================

class UserSettings(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True, unique=True)
    data: Dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    updated_at: datetime = Field(default_factory=utcnow)


# ============================ Google Calendar ============================
# Synchro optionnelle, par utilisateur : une notask (ou une ligne à cocher)
# datée est répercutée comme événement dans Google Calendar. Compromis de
# chiffrement explicitement accepté par l'utilisateur (pas supposé) : pour
# les notasks/lignes AVEC échéance seulement, le serveur voit désormais le
# titre en clair (voir Note.calendar_title / NoteItem.calendar_title
# ci-dessous), en plus de la date déjà en clair aujourd'hui (due_at). Le
# reste (description, contenu, pièces jointes, notasks sans échéance) reste
# chiffré de bout en bout comme avant, intégralement inchangé.
#
# Cette table ne doit JAMAIS être exposée via /api/settings (objet JSON
# libre renvoyé tel quel au client) : refresh_token/access_token y seraient
# sinon reservis au client à chaque lecture des réglages. Elle vit dans sa
# propre table, avec son propre routeur (app/routers/google.py), dont aucune
# route ne renvoie jamais ces deux champs — seulement un statut
# connecté/déconnecté/à reconnecter (needs_reauth) et l'e-mail du compte.

class GoogleAppConfig(SQLModel, table=True):
    """Réglages Google de PORTÉE INSTALLATION — seulement l'adresse publique
    aujourd'hui (base_url). Les identifiants OAuth (Client ID/Secret) ont
    été retirés d'ici (bascule franche demandée) : ils sont désormais PAR
    UTILISATEUR, voir GoogleUserAppConfig plus bas. Cette table reste une
    seule ligne pour toute l'installation, mais plus aucun champ secret."""
    id: Optional[int] = Field(default=None, primary_key=True)
    # Adresse publique de l'installation (ex. https://notask.example.com),
    # relevée automatiquement lors de la connexion Google (le callback OAuth
    # est la seule requête où le serveur connaît à coup sûr son adresse
    # publique vue du navigateur, voir _redirect_uri dans routers/google.py).
    # Sert à construire le lien « Ouvrir dans notask » mis dans la
    # description des événements — la synchro n'a sinon aucun moyen de
    # deviner cette adresse, aucun contexte de requête ne lui parvenant.
    # Repli sur la variable d'environnement APP_BASE_URL.
    base_url: Optional[str] = Field(default=None, max_length=500)
    updated_at: datetime = Field(default_factory=utcnow)


class GoogleUserAppConfig(SQLModel, table=True):
    """Identifiants OAuth Google (Client ID/Secret Google Cloud) PAR
    UTILISATEUR — remplace l'ancien réglage global (GoogleAppConfig.
    client_id/client_secret, retirés). Table dédiée plutôt qu'extension de
    GoogleAccount : GoogleAccount n'existe qu'APRÈS une connexion Google
    réussie (créé dans callback()), alors qu'il faut pouvoir enregistrer ces
    identifiants AVANT de se connecter (connect() vérifie is_configured()
    avant même de rediriger vers Google) — une table à part, indépendante
    du statut de connexion, évite ce problème d'ordre. Plus de repli sur les
    variables d'environnement GOOGLE_CLIENT_ID/GOOGLE_CLIENT_SECRET (même
    bascule franche : il n'y a plus de réglage partagé du tout). Comme
    GoogleAccount, jamais renvoyée telle quelle à un client (voir
    GoogleUserConfigOut plus bas, qui ne renvoie jamais client_secret)."""
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True, unique=True)
    client_id: Optional[str] = Field(default=None, max_length=500)
    client_secret: Optional[str] = Field(default=None, max_length=500)
    updated_at: datetime = Field(default_factory=utcnow)


class GoogleUserConfigOut(SQLModel):
    client_id: Optional[str] = None
    has_secret: bool = False


class GoogleUserConfigIn(SQLModel):
    client_id: str = Field(min_length=1, max_length=500)
    # Vide/absent => on garde le secret déjà enregistré (voir set_my_config
    # dans routers/google.py) : évite d'avoir à le retaper si seul le Client
    # ID change, et permet à l'UI de ne jamais réafficher le secret existant
    # en clair dans le champ.
    client_secret: Optional[str] = Field(default=None, max_length=500)


class GoogleCalendarIn(SQLModel):
    """Agenda de destination choisi dans Profil. Un identifiant d'agenda
    Google est soit "primary", soit une adresse (…@group.calendar.google.com
    pour un agenda secondaire) — d'où une simple chaîne, saisissable à la
    main quand la liste déroulante n'est pas disponible (voir SCOPES dans
    google_calendar.py)."""
    calendar_id: str = Field(min_length=1, max_length=200)


class GoogleAccount(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True, unique=True)
    # E-mail du compte Google connecté — affichage seulement, jamais utilisé
    # pour l'authentification elle-même.
    email: Optional[str] = Field(default=None, max_length=200)
    refresh_token: str = Field(max_length=1000)
    access_token: Optional[str] = Field(default=None, max_length=1000)
    access_token_expires_at: Optional[datetime] = None
    # "primary" par défaut : le calendrier principal du compte Google. Pas
    # de sélecteur de calendrier dans cette première version.
    calendar_id: str = Field(default="primary", max_length=200)
    # Jeton de tirage incrémental (Google Calendar Events.list?syncToken=...)
    # — permet de ne récupérer que ce qui a changé côté Google depuis le
    # dernier passage, sans tout retélécharger. None => prochain tirage fait
    # une synchro complète et initialise ce jeton.
    sync_token: Optional[str] = Field(default=None, max_length=2000)
    # Deux fonctions distinctes derrière UN SEUL compte Google : l'agenda et
    # les sauvegardes sur Drive. Chacune s'active séparément — relier son
    # compte pour déposer des sauvegardes ne doit pas imposer d'envoyer ses
    # échéances chez Google, ni l'inverse. Vrai par défaut pour les comptes
    # déjà reliés avant l'ajout de ces colonnes : leur agenda fonctionnait,
    # il doit continuer sans intervention.
    calendar_enabled: bool = True
    drive_enabled: bool = True
    # Calendritasks : afficher/gérer les agendas Google (voir
    # app/google_overlay.py). Faux par défaut : rien n'est lu chez Google sans
    # que l'utilisateur l'ait activé. visible_calendars = liste JSON des id
    # d'agendas affichés, None = ceux cochés côté Google.
    calendars_view_enabled: bool = False
    visible_calendars: Optional[str] = Field(default=None, max_length=20000)
    # Agendas dont les RDV à venir rejoignent la colonne d'échéances (JSON ;
    # None = mêmes agendas que visible_calendars).
    agenda_calendars: Optional[str] = Field(default=None, max_length=20000)
    # {id d'agenda: ISO} — date à laquelle chaque agenda a été coché
    # « Échéances » : seuls ses RDV passés APRÈS cette date (et non validés)
    # remontent « en retard », sans quoi cocher un agenda ancien inonderait
    # la colonne de retards.
    agenda_depuis: Optional[str] = Field(default=None, max_length=40000)
    # Agendas (Google, virtuels, externes « ics:<id> ») dont les RDV
    # RÉCURRENTS ne comptent PAS en échéances (liste JSON ; None = aucun).
    recurrents_exclus: Optional[str] = Field(default=None, max_length=20000)  # obsolète (0.9139), ignoré
    # Séries récurrentes EXCLUES des échéances, une par une : liste JSON de
    # paires [calendar_id, recurring_event_id] (Google, virtuels, « ics:<id> »).
    series_exclues: Optional[str] = Field(default=None, max_length=60000)
    # Agendas proposés dans Calendritasks (bouton Options ; JSON ; None = tous).
    # Seuls ceux-là apparaissent dans la barre d'agendas, où visible_calendars
    # les affiche ou les masque.
    available_calendars: Optional[str] = Field(default=None, max_length=20000)
    # Dossier Google Drive où déposer les sauvegardes, choisi par
    # l'utilisateur dans Outils. None => aucune destination configurée, les
    # boutons Drive restent alors inactifs. Le NOM est mémorisé à côté de
    # l'identifiant uniquement pour l'affichage : le rappeler à Drive à
    # chaque ouverture d'écran coûterait un appel réseau pour une étiquette.
    drive_folder_id: Optional[str] = Field(default=None, max_length=200)
    drive_folder_name: Optional[str] = Field(default=None, max_length=400)
    # Posé à vrai dès qu'un rafraîchissement de jeton échoue (refresh_token
    # révoqué ou expiré côté Google) — c'est le repère affiché côté client
    # ("reconnexion nécessaire") plutôt que de deviner depuis un code
    # d'erreur HTTP à chaque fois.
    needs_reauth: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class GoogleAccountStatus(SQLModel):
    """Ce que /api/google/status renvoie — jamais les jetons eux-mêmes."""
    connected: bool
    email: Optional[str] = None
    needs_reauth: bool = False
    # Interrupteurs par fonction (voir GoogleAccount). Renvoyés même quand le
    # compte n'est pas relié : le client s'en sert pour décider d'afficher ou
    # non le bloc Drive et l'alerte de reconnexion, il lui faut donc toujours
    # une valeur plutôt qu'un champ absent à interpréter.
    calendar_enabled: bool = True
    drive_enabled: bool = True
    calendars_view_enabled: bool = False


class GoogleFeaturesIn(SQLModel):
    """Activation/désactivation des deux fonctions, depuis Profil."""
    calendar_enabled: bool
    drive_enabled: bool
    # Absent = inchangé (client antérieur qui n'envoie que les deux autres).
    calendars_view_enabled: Optional[bool] = None


class GoogleOverlayVisibleIn(SQLModel):
    """Agendas Google affichés dans Calendritasks."""
    visible: List[str]


class GoogleOverlaySeriesIn(SQLModel):
    """Inclure / exclure UNE série récurrente des échéances."""
    calendar_id: str = Field(min_length=1, max_length=300)
    series_id: str = Field(min_length=1, max_length=1100)
    included: bool


class GoogleOverlayEventIn(SQLModel):
    """RDV Google créé/modifié depuis Calendritasks. start/end : date
    AAAA-MM-JJ (all_day, fin INCLUSIVE) ou datetime ISO avec fuseau."""
    summary: Optional[str] = Field(default=None, max_length=1000)
    description: Optional[str] = Field(default=None, max_length=8000)
    location: Optional[str] = Field(default=None, max_length=1000)
    all_day: Optional[bool] = None
    start: Optional[str] = Field(default=None, max_length=40)
    end: Optional[str] = Field(default=None, max_length=40)


# État CSRF éphémère du flux OAuth (voir app/routers/google.py connect()/
# callback()). Un identifiant aléatoire opaque tient lieu de paramètre
# `state` envoyé à Google — la clé JWT du site n'est elle-même jamais
# transmise à Google, seulement à /api/google/connect (notre propre
# serveur, en HTTPS). Ligne à usage unique, supprimée dès consommée par
# callback() ou si expirée (nettoyage paresseux, comme _purge_expired_trash
# dans routers/notes.py — même philosophie : pas de tâche planifiée).
class ExternalCalendar(SQLModel, table=True):
    """Agenda externe en lecture seule (abonnement iCal/ICS : adresse secrète
    Google, calendrier publié Outlook, iCloud public…) affiché dans
    Calendritasks — voir app/external_calendars.py. L'URL est stockée EN
    CLAIR : c'est le serveur qui la télécharge (un navigateur ne le peut pas,
    CORS). Les événements eux-mêmes ne sont jamais stockés."""
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    name: str = Field(max_length=200)
    url: str = Field(max_length=2000)
    color: str = Field(default="#7986cb", max_length=7)
    available: bool = True   # proposé dans la barre d'agendas
    visible: bool = True     # affiché (bascule de la barre d'agendas)
    in_agenda: bool = False  # RDV à venir dans la colonne d'échéances
    in_agenda_since: Optional[datetime] = None  # cf. GoogleAccount.agenda_depuis
    created_at: datetime = Field(default_factory=utcnow)


class CalendarEventDone(SQLModel, table=True):
    """RDV Google / agenda externe « validé » depuis notask (case cochée) :
    rien n'est modifié à la source, le RDV quitte seulement les échéances de
    notask et passe dans sa corbeille (30 jours affichés). Le titre est
    CHIFFRÉ côté client (même DEK que les notes) : seul affichage de la
    corbeille. La ligne est gardée 120 jours (au-delà de la fenêtre de
    lecture des retards) pour que le RDV ne réapparaisse pas en retard une
    fois sorti de la corbeille."""
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    calendar_id: str = Field(max_length=300)
    event_id: str = Field(max_length=1100)
    start: str = Field(max_length=40)
    title_enc: str = Field(default="", max_length=6000)
    done_at: datetime = Field(default_factory=utcnow)
    hidden_from_trash: bool = False


class CalendarEventDoneIn(SQLModel):
    calendar_id: str = Field(min_length=1, max_length=300)
    event_id: str = Field(min_length=1, max_length=1100)
    start: str = Field(min_length=1, max_length=40)
    title_enc: str = Field(default="", max_length=6000)


class ExternalCalendarIn(SQLModel):
    name: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=8, max_length=2000)
    color: str = Field(default="#7986cb", regex=r"^#[0-9a-fA-F]{6}$")


class ExternalCalendarUpdate(SQLModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    color: Optional[str] = Field(default=None, regex=r"^#[0-9a-fA-F]{6}$")
    available: Optional[bool] = None
    visible: Optional[bool] = None
    in_agenda: Optional[bool] = None


class GoogleOAuthState(SQLModel, table=True):
    state: str = Field(primary_key=True, max_length=64)
    user_id: int = Field(foreign_key="user.id", index=True)
    created_at: datetime = Field(default_factory=utcnow)


# ================================= Notes =================================
# La note est le seul objet que l'utilisateur crée.
#
# Une note porte éventuellement une échéance (`due_at`). Dans ce cas elle
# devient une tâche : elle apparaît dans la vue Tâches et devient cochable.
# Sans échéance, c'est une note ordinaire, non cochable.
#
# Chaque case à cocher d'une note peut elle aussi porter sa propre échéance.
# La ligne devient alors une tâche à part entière, sans changer d'apparence
# à l'intérieur de la note.

class NoteBase(SQLModel):
    # 2000 plutôt que les 300 caractères d'origine : titre/description sont
    # potentiellement chiffrés de bout en bout côté client (voir app.js
    # encryptField()), et le texte chiffré + IV + balise + base64 peut peser
    # plusieurs fois la taille du texte en clair. Le serveur ne voit qu'une
    # chaîne opaque, il n'a pas à comprendre son contenu.
    title: str = Field(default="", max_length=2000)
    # Sous-titre facultatif, affiché en italique entre le titre et le
    # contenu — masqué entièrement s'il est vide (voir NoteOut côté clients).
    description: str = Field(default="", max_length=2000)
    content: str = ""
    color: str = Field(default="default", max_length=20)
    pinned: bool = False
    archived: bool = False
    is_checklist: bool = False
    # Échéance de la note entière. Non nulle => c'est une tâche.
    due_at: Optional[datetime] = None
    # Fin de plage, facultative. Non nulle => l'échéance couvre une PÉRIODE
    # (due_at -> due_end_at) au lieu d'un instant, et l'événement Google
    # correspondant dure jusque-là au lieu des 30 minutes par défaut (voir
    # DEFAULT_DURATION dans google_calendar.py). Toujours None quand due_at
    # l'est : une fin sans début n'aurait aucun sens.
    due_end_at: Optional[datetime] = None
    # Mode « journée complète » : l'échéance (et sa fin de plage éventuelle)
    # ne porte plus d'heure significative. due_at/due_end_at restent des
    # datetime (schéma inchangé) mais valent alors minuit UTC du jour choisi
    # PAR CONVENTION — pas une conversion depuis un fuseau local (voir
    # partsToIso vs. la construction dédiée côté client, app.js). C'est ce
    # qui permet de relire la date telle quelle (due_at.date()) sans jamais
    # se soucier d'un décalage horaire, y compris pour l'événement Google
    # Calendar correspondant (voir _event_body dans google_calendar.py).
    all_day: bool = False
    # Récurrence de l'échéance de la notask entière : "weekly" ou "yearly",
    # None sinon. Sans effet tant que la notask n'est pas cochée terminée —
    # voir next_recurrence() : la reprogrammation n'a lieu qu'à ce moment-là,
    # jamais avant (update_note dans routers/notes.py).
    recur: Optional[str] = Field(default=None, max_length=20)  # 0.9294 : fin de série
    # Icône facultative affichée à gauche de la note (clé parmi un jeu fixe,
    # voir ICON_KEYS dans app/routers/notes.py).
    icon: Optional[str] = Field(default=None, max_length=40)
    # Masque le contenu de la notask dans la mosaïque d'accueil derrière une
    # animation de caractères (voir .matrix-mask côté client). Protection
    # visuelle contre un regard ou une photo par-dessus l'épaule, rien de
    # plus : le contenu part et revient en clair comme n'importe quel autre,
    # et reste lisible dès qu'on ouvre la notask.
    masked: bool = False
    # Vrai si le corps contient autre chose que des lignes à cocher (texte,
    # image, note vocale…). Calculé par le CLIENT (le contenu est chiffré) ;
    # seul ce oui/non est en clair. None = inconnu (notask d'avant 0.9152) :
    # traité comme une liste pure. Voir archiver_si_tout_coche.
    has_extra: Optional[bool] = None
    # Ancienne préférence persistante de masquage des lignes cochées. Gardée
    # pour compatibilité des données ; l'interface les masque désormais par
    # défaut et la réapparition est volontairement temporaire.
    #
    # TROIS états, et non un simple booléen :
    #   None  -> pas de choix explicite, on suit le défaut de la VUE
    #   True  -> masquées, False -> visibles (choix de l'utilisateur)
    # Aucun nouvel usage côté interface : l'état temporaire est réinitialisé
    # à chaque ouverture ou rechargement de la mosaïque.
    hide_checked: Optional[bool] = None

    # Cf. _due_at_utc() en tête de fichier — rétablit l'étiquette UTC perdue
    # par SQLite/SQLAlchemy à la lecture, pour toute classe héritant de
    # NoteBase (NoteOut, NoteCreate).
    @field_validator("due_at", "due_end_at", mode="after")
    @classmethod
    def _due_at_tz(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _due_at_utc(v)


class Note(NoteBase, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    done: bool = False
    done_at: Optional[datetime] = None
    # Corbeille : non nul => la note est "supprimée" mais pas encore purgée.
    # Une suppression normale (bouton corbeille sur la carte) se contente de
    # poser cette date ; la suppression définitive (fichiers, lignes, pièces
    # jointes, historique) n'a lieu que 30 jours plus tard (purge auto, voir
    # _purge_expired_trash dans app/routers/notes.py) ou en resupprimant une
    # note déjà en corbeille. Une note en corbeille n'apparaît plus dans
    # aucune autre vue (notes, archives, tâches), voir list_notes()/tasks.py.
    trashed_at: Optional[datetime] = None
    # --- Synchro Google Calendar (voir bloc "Google Calendar" plus haut) ---
    # Miroir en clair du titre, envoyé par le client UNIQUEMENT quand due_at
    # est posée (c'est lui, jamais `title` qui reste chiffré, qui sert à
    # construire l'événement Google). Remis à None dès que due_at est retiré,
    # que la notask est archivée ou mise à la corbeille (voir update_note/
    # delete_note dans routers/notes.py) — évite qu'un titre en clair traîne
    # au-delà du moment où il sert réellement.
    calendar_title: Optional[str] = Field(default=None, max_length=2000)
    # Identifiant de l'événement côté Google, pour le retrouver au moment de
    # le mettre à jour ou le supprimer. None => jamais synchronisé (compte
    # non connecté, ou pas encore d'échéance au moment de la création).
    google_event_id: Optional[str] = Field(default=None, max_length=200)
    # Redéclaré ici avec NOT NULL + server_default '' (contrairement à la
    # version héritée de NoteBase, nullable par défaut) : sans quoi la
    # migration ajoutant cette colonne à une table `note` déjà peuplée
    # laisse les anciennes notes à NULL, et NoteOut (description: str, non
    # optionnel) refuse alors de les sérialiser — même piège que label_ids.
    description: str = Field(
        default="",
        max_length=2000,
        sa_column=Column(String(2000), nullable=False, server_default=""),
    )
    # Identifiants des libellés (catégories) attachés à la note.
    # Stocké en JSON plutôt qu'en table de liaison : une note appartenant à
    # un seul utilisateur, une petite liste d'entiers suffit.
    # NOT NULL + server_default '[]' : la migration ajoutant cette colonne à
    # une table `note` déjà peuplée (déploiement existant) doit pouvoir
    # remplir les lignes existantes avec une liste vide, jamais NULL — sinon
    # la sérialisation NoteOut (List[int]) échoue sur les anciennes notes.
    label_ids: List[int] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False, server_default="[]"),
    )
    # Ordre manuel (glisser-déposer dans la mosaïque). Plus grand = plus haut
    # dans la liste. Initialisé à l'horloge de création, comme le tri par
    # date précédent ; les notes déjà en base avant cette colonne reçoivent 0
    # via la migration et retombent alors sur le tri par updated_at (tri
    # secondaire dans notes.py), donc aucune note existante ne "saute".
    position: float = Field(default_factory=time.time)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    items: List["NoteItem"] = Relationship(
        back_populates="note",
        sa_relationship_kwargs={"cascade": "all, delete-orphan", "order_by": "NoteItem.position"},
    )
    attachments: List["NoteAttachment"] = Relationship(
        back_populates="note",
        sa_relationship_kwargs={"cascade": "all, delete-orphan", "order_by": "NoteAttachment.created_at"},
    )
    versions: List["NoteVersion"] = Relationship(
        back_populates="note",
        sa_relationship_kwargs={"cascade": "all, delete-orphan", "order_by": "NoteVersion.created_at"},
    )


class NoteItem(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    note_id: int = Field(foreign_key="note.id", index=True)
    # Cf. NoteBase.title : marge pour le texte chiffré de bout en bout.
    text: str = Field(default="", max_length=3000)
    checked: bool = False
    position: int = 0
    # Échéance propre à la ligne. Non nulle => la ligne est une tâche.
    due_at: Optional[datetime] = None
    # Cf. NoteBase.due_end_at — fin de plage facultative, à l'échelle de la ligne.
    due_end_at: Optional[datetime] = None
    # Cf. NoteBase.all_day — même principe, à l'échelle de la ligne.
    all_day: bool = False
    # Cf. NoteBase.recur — même principe, à l'échelle de la ligne.
    recur: Optional[str] = Field(default=None, max_length=20)  # 0.9294 : fin de série
    # Cf. Note.calendar_title/google_event_id — même principe, à l'échelle
    # de la ligne : une ligne à cocher datée devient elle-même un événement
    # Google Calendar séparé, indépendant de celui de la notask parente.
    calendar_title: Optional[str] = Field(default=None, max_length=3000)
    google_event_id: Optional[str] = Field(default=None, max_length=200)
    # Archivage/corbeille à l'échelle de la LIGNE, indépendamment de la
    # notask parente : depuis la vue "notasks prévues", une ligne datée
    # s'archive ou se jette seule, sans emporter les autres lignes de sa
    # notask. Une ligne ainsi mise de côté disparaît des tâches et de Google
    # Calendar, mais reste dans sa notask d'origine (voir renderNotes, qui
    # la masque, et le commentaire de sync_item).
    archived: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default="0"))
    trashed_at: Optional[datetime] = None
    # Moment où la ligne a été cochée (None si décochée). Pendant de
    # Note.done_at : sert à garder une ligne terminée 7 jours dans la colonne
    # « terminées » de la vue Notasks prévues (voir list_tasks, recent_done_days).
    # Tenu à jour par l'écouteur `_horodater_coche` ci-dessous, pas à la main :
    # une ligne se coche par une demi-douzaine de chemins différents.
    checked_at: Optional[datetime] = None

    note: Optional[Note] = Relationship(back_populates="items")


class NoteItemIn(SQLModel):
    id: Optional[int] = None
    text: str = ""
    checked: bool = False
    due_at: Optional[datetime] = None
    calendar_title: Optional[str] = None
    due_end_at: Optional[datetime] = None
    all_day: bool = False
    recur: Optional[str] = None


class NoteItemUpdate(SQLModel):
    text: Optional[str] = None
    checked: Optional[bool] = None
    due_at: Optional[datetime] = None
    calendar_title: Optional[str] = None
    due_end_at: Optional[datetime] = None
    all_day: Optional[bool] = None
    recur: Optional[str] = None
    archived: Optional[bool] = None
    # True = mettre à la corbeille, False = en sortir. Un booléen côté API
    # plutôt que la date brute : le client n'a pas à fabriquer d'horodatage,
    # et la valeur nulle garde son sens habituel ("champ non fourni").
    trashed: Optional[bool] = None


class NoteItemOut(SQLModel):
    id: int
    text: str
    checked: bool
    position: int
    due_at: Optional[datetime] = None
    due_end_at: Optional[datetime] = None
    all_day: bool = False
    recur: Optional[str] = None
    google_event_id: Optional[str] = None
    archived: bool = False

    @field_validator("due_at", "due_end_at", mode="after")
    @classmethod
    def _due_at_tz(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _due_at_utc(v)


class ArchivedItemOut(SQLModel):
    """Ligne à cocher archivée seule, affichée dans les Archives comme une
    ligne (pas comme une carte de notask) — même présentation que dans
    "notasks prévues". due_at facultatif ici, contrairement à TaskOut : une
    ligne peut avoir été archivée puis avoir perdu son échéance."""
    id: int
    note_id: int
    text: str
    checked: bool
    due_at: Optional[datetime] = None
    due_end_at: Optional[datetime] = None
    all_day: bool = False
    color: str
    icon: Optional[str] = None
    note_title: Optional[str] = None

    @field_validator("due_at", "due_end_at", mode="after")
    @classmethod
    def _due_at_tz(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _due_at_utc(v)


class TrashedItemOut(SQLModel):
    """Ligne à cocher mise SEULE à la corbeille (NoteItem.trashed_at posé,
    notask parente elle-même hors corbeille) — pendant d'ArchivedItemOut,
    affichée en Corbeille plutôt qu'en Archives. `trashed_at` sert au
    décompte avant purge définitive (voir TRASH_RETENTION_DAYS)."""
    id: int
    note_id: int
    text: str
    checked: bool
    trashed_at: datetime
    color: str
    icon: Optional[str] = None
    note_title: Optional[str] = None


class NoteCreate(NoteBase):
    items: List[NoteItemIn] = []
    label_ids: List[int] = []
    # Cf. Note.calendar_title — miroir en clair du titre, fourni par le
    # client uniquement quand due_at est posée dès la création.
    calendar_title: Optional[str] = None


class NoteUpdate(SQLModel):
    title: Optional[str] = None
    description: Optional[str] = None
    content: Optional[str] = None
    color: Optional[str] = None
    pinned: Optional[bool] = None
    archived: Optional[bool] = None
    is_checklist: Optional[bool] = None
    due_at: Optional[datetime] = None
    due_end_at: Optional[datetime] = None
    all_day: Optional[bool] = None
    recur: Optional[str] = None
    done: Optional[bool] = None
    items: Optional[List[NoteItemIn]] = None
    label_ids: Optional[List[int]] = None
    icon: Optional[str] = None
    masked: Optional[bool] = None
    has_extra: Optional[bool] = None
    hide_checked: Optional[bool] = None
    # Nouvelle position manuelle (glisser-déposer) ; voir Note.position.
    position: Optional[float] = None
    # Cf. Note.calendar_title.
    calendar_title: Optional[str] = None


# ============================= Pièces jointes =============================
# Fichier arbitraire (image, document...) rattaché à une note. Comme le
# reste du contenu, il est chiffré de bout en bout côté client avant l'envoi
# (voir encryptBinary()/apiUpload() dans app.js) : le serveur ne stocke que
# des octets opaques et un petit champ `enc_meta` (nom + type MIME, chiffré
# de la même façon que title/description via encryptField). Il ne connaît
# jamais le nom réel ni le contenu du fichier.
#
# Les octets chiffrés vivent sur disque (DATA_DIR/attachments), pas en base
# — un blob de plusieurs Mo n'a rien à faire dans une colonne SQLite. Seul
# le nom de stockage (un UUID généré serveur, jamais le nom d'origine) est
# conservé ici pour retrouver le fichier.

class NoteAttachment(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    note_id: int = Field(foreign_key="note.id", index=True)
    # Nom de fichier sur disque (DATA_DIR/attachments/<storage_name>) —
    # généré côté serveur (uuid4), sans rapport avec le nom d'origine.
    storage_name: str = Field(max_length=64)
    # JSON {"name": ..., "mime": ...} chiffré côté client, même format que
    # les autres champs texte (préfixe "e1:" généré par encryptField).
    enc_meta: str = Field(max_length=2000)
    # Taille en octets du blob chiffré stocké sur disque. Non sensible (ne
    # révèle pas le contenu), conservée en clair pour l'affichage ("2,3 Mo")
    # sans avoir à déchiffrer ni à relire le fichier.
    size: int = 0
    created_at: datetime = Field(default_factory=utcnow)

    note: Optional[Note] = Relationship(back_populates="attachments")


class AttachmentOut(SQLModel):
    id: int
    enc_meta: str
    size: int
    created_at: datetime


class NoteOut(NoteBase):
    id: int
    done: bool
    done_at: Optional[datetime] = None
    trashed_at: Optional[datetime] = None
    label_ids: List[int] = []
    position: float = 0.0
    created_at: datetime
    updated_at: datetime
    items: List[NoteItemOut] = []
    attachments: List[AttachmentOut] = []
    # Cf. Note.google_event_id — indicateur "synchronisé avec Google" côté
    # client, jamais calendar_title en retour (redondant avec title une fois
    # affiché, inutile de le renvoyer).
    google_event_id: Optional[str] = None


# =============================== Historique ================================
# Instantané complet d'une notask (champs + lignes + pièces jointes) pris
# juste avant un changement qui pourrait faire perdre quelque chose :
# modification de contenu réellement différente, suppression d'une pièce
# jointe, remplacement d'une image via l'éditeur (voir POST
# /notes/{id}/versions dans app/routers/note_versions.py). Déclenché par le
# client, pas automatiquement à chaque PATCH : le serveur ne peut pas savoir
# si le contenu chiffré a réellement changé (chaque chiffrement produit un
# texte différent même à plaintext égal, IV aléatoire), seul le client a le
# texte en clair pour comparer avant/après de façon fiable.
#
# Chaque note ne garde que ses 10 derniers instantanés (voir _prune_versions
# dans le routeur) — au-delà, le plus ancien est supprimé, fichiers de
# sauvegarde de pièces jointes compris.

class NoteVersion(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    note_id: int = Field(foreign_key="note.id", index=True)
    created_at: datetime = Field(default_factory=utcnow, index=True)

    title: str = Field(default="", max_length=2000)
    description: str = Field(default="", max_length=2000)
    content: str = ""
    color: str = Field(default="default", max_length=20)
    is_checklist: bool = False
    due_at: Optional[datetime] = None
    icon: Optional[str] = Field(default=None, max_length=40)
    label_ids: List[int] = Field(default_factory=list, sa_column=Column(JSON, nullable=False, server_default="[]"))

    note: Optional[Note] = Relationship(back_populates="versions")
    items: List["NoteVersionItem"] = Relationship(
        back_populates="version",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )
    attachments: List["NoteVersionAttachment"] = Relationship(
        back_populates="version",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )


class NoteVersionItem(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    version_id: int = Field(foreign_key="noteversion.id", index=True)
    text: str = Field(default="", max_length=3000)
    checked: bool = False
    due_at: Optional[datetime] = None

    version: Optional[NoteVersion] = Relationship(back_populates="items")


class NoteVersionAttachment(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    version_id: int = Field(foreign_key="noteversion.id", index=True)
    # Pièce jointe vivante dont ceci était la copie au moment de
    # l'instantané — sert à décider, à la restauration, s'il faut écraser
    # une pièce jointe existante (même id encore présent) ou en recréer une
    # (id disparu depuis, supprimée ou jamais réassociée). Ne référence pas
    # une ligne réelle (pas de foreign_key) : cette pièce jointe a pu être
    # supprimée depuis sans que l'instantané n'en soit affecté.
    original_attachment_id: Optional[int] = None
    # Copie des octets chiffrés au moment de l'instantané, sous
    # DATA_DIR/attachment_versions/<storage_name> — un fichier séparé de
    # DATA_DIR/attachments, jamais modifié après coup, contrairement à la
    # pièce jointe vivante qui peut être réécrite par l'éditeur d'image.
    storage_name: str = Field(max_length=64)
    enc_meta: str = Field(max_length=2000)
    size: int = 0

    version: Optional[NoteVersion] = Relationship(back_populates="attachments")


class NoteVersionListItem(SQLModel):
    """Résumé affiché dans la liste de l'historique — pas le détail complet
    (contenu/items/pièces jointes), volontairement léger."""
    id: int
    created_at: datetime
    title: str
    color: str
    icon: Optional[str] = None


class NoteVersionAttachmentOut(SQLModel):
    id: int
    enc_meta: str
    size: int


class NoteVersionItemOut(SQLModel):
    text: str
    checked: bool
    due_at: Optional[datetime] = None

    @field_validator("due_at", mode="after")
    @classmethod
    def _due_at_tz(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _due_at_utc(v)


class NoteVersionDetail(NoteVersionListItem):
    description: str
    content: str
    is_checklist: bool
    due_at: Optional[datetime] = None
    label_ids: List[int] = []
    items: List[NoteVersionItemOut] = []

    @field_validator("due_at", mode="after")
    @classmethod
    def _due_at_tz(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _due_at_utc(v)
    attachments: List[NoteVersionAttachmentOut] = []


# ================================ Libellés ================================
# Catégories façon Keep : un nom, affiché dans le menu latéral. Une note peut
# en porter plusieurs (via Note.label_ids).

class LabelBase(SQLModel):
    name: str = Field(min_length=1, max_length=50)
    # Couleur de fond du libellé dans le menu latéral — indépendante de la
    # couleur d'une note quelconque ; None = pas de couleur (fond neutre,
    # seulement mis en évidence au survol comme les autres entrées du menu).
    color: Optional[str] = Field(default=None, max_length=20)
    # Catégorie « masquée » : purement visuel, ne filtre rien. Les notes qui
    # portent ce libellé restent dans la page principale mais s'affichent en
    # transparence (voir ICONS.eye côté client) — contrairement à n.masked
    # (Note), qui cache le CONTENU d'une notask précise derrière un rideau.
    hidden: bool = Field(default=False)


class Label(LabelBase, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    created_at: datetime = Field(default_factory=utcnow)
    # Ordre manuel (glisser-déposer dans le menu latéral). Plus grand = plus
    # haut dans la liste — même convention que Note.position. Les libellés
    # déjà en base avant cette colonne reçoivent 0 via la migration et
    # retombent alors sur le tri par nom (repli secondaire, voir
    # list_labels() dans labels.py), donc aucun libellé existant ne "saute".
    position: float = Field(default_factory=time.time)


class LabelCreate(LabelBase):
    pass


class LabelUpdate(SQLModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=50)
    color: Optional[str] = None
    position: Optional[float] = None
    hidden: Optional[bool] = None


class LabelOut(LabelBase):
    id: int
    created_at: datetime
    position: float = 0.0


# ================================ Tâches ================================
# Aucune table : une tâche est une vue sur une note datée ou sur une ligne
# à cocher datée. Rien ne se crée ici, tout naît d'une note.

class TaskOut(SQLModel):
    kind: str            # "note" ou "item"
    id: int              # identifiant de la note ou de la ligne
    note_id: int         # note d'origine, toujours renseignée
    note_title: str      # pour situer une ligne dans sa note
    text: str            # libellé affiché
    due_at: datetime
    # Cf. NoteBase.due_end_at — non nulle => la tâche couvre une période.
    due_end_at: Optional[datetime] = None
    all_day: bool = False
    done: bool
    color: str
    # Icône de la note d'origine (même pour une tâche issue d'une ligne à
    # cocher) — affichée dans la colonne d'échéances (voir renderAgenda()
    # dans app.js), None si la note n'en a pas.
    icon: Optional[str] = None
    # Cf. NoteBase.recur — reflète la récurrence de la notask/ligne
    # d'origine ; utilisé côté client pour afficher l'icône de récurrence
    # dans la colonne d'échéances.
    recur: Optional[str] = None
    bucket: str          # "late" | "today" | "imminent" | "upcoming" | "done"

    @field_validator("due_at", "due_end_at", mode="after")
    @classmethod
    def _due_at_tz(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _due_at_utc(v)


class TaskDone(SQLModel):
    done: bool


# Horodatage de la coche, posé à CHAQUE changement de NoteItem.checked quel
# que soit le chemin (vue des échéances, édition, remplacement des lignes,
# widget Android…). Un écouteur plutôt qu'une ligne ajoutée dans chaque
# route : il suffisait d'en oublier une pour qu'une ligne cochée n'ait
# jamais de date, et reste donc invisible dans « terminées ».
from sqlalchemy import event  # noqa: E402


@event.listens_for(NoteItem.checked, "set")
def _horodater_coche(item, valeur, ancienne, _initiator):
    if valeur and not ancienne:
        item.checked_at = utcnow()
    elif not valeur:
        item.checked_at = None
