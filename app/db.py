import os
from pathlib import Path

from sqlalchemy import inspect, text
from sqlmodel import Session, SQLModel, create_engine

DATA_DIR = Path(os.getenv("NOTASK_DATA_DIR", "/data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DATA_DIR / 'notask.db'}")

engine = create_engine(
    DATABASE_URL,
    echo=False,
    connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {},
)


def _sqlite_default_literal(col) -> str:
    """Valeur de repli pour une colonne NOT NULL ajoutée à une table existante.

    SQLite exige une valeur par défaut pour ADD COLUMN dès que la colonne est
    NOT NULL et que la table contient déjà des lignes. On choisit une valeur
    neutre selon le type ; sans correspondance connue, la contrainte NOT NULL
    est abandonnée plutôt que de faire échouer le démarrage.
    """
    try:
        # `python_type` est une propriété qui peut lever NotImplementedError
        # (pas seulement AttributeError) pour certains types SQLAlchemy —
        # getattr(..., default) n'intercepte que l'absence d'attribut, pas
        # une exception levée par le getter. Sans ce try/except, une colonne
        # NOT NULL de type Float (ex. Note.position) fait planter la
        # migration au démarrage au lieu de simplement perdre sa contrainte.
        python_type = col.type.python_type
    except (NotImplementedError, AttributeError):
        python_type = None
    if python_type is bool:
        return "0"
    if python_type in (int,):
        return "0"
    if python_type in (float,):
        return "0.0"
    if python_type is str:
        return "''"
    return ""  # type inconnu : pas de contrainte NOT NULL imposée


def _migrate_sqlite_schema() -> None:
    """Ajoute les colonnes manquantes aux tables déjà existantes.

    Nécessaire car un déploiement peut réutiliser un volume /data créé par
    une version antérieure du modèle de données : `create_all` ne crée que
    les tables absentes, jamais les colonnes manquantes sur une table déjà
    en place.
    """
    if engine.dialect.name != "sqlite":
        return  # migration écrite spécifiquement pour SQLite, seul backend utilisé ici

    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    with engine.begin() as conn:
        for table in SQLModel.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue  # table absente : create_all vient de la créer au complet

            existing_columns = {c["name"] for c in inspector.get_columns(table.name)}
            for col in table.columns:
                if col.name in existing_columns:
                    continue

                col_type = col.type.compile(dialect=engine.dialect)
                clause = f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {col_type}'

                if not col.nullable:
                    # Le modèle peut préciser explicitement la valeur de repli
                    # (ex. server_default="[]" pour une colonne JSON) : on lui
                    # fait confiance avant de retomber sur l'heuristique par type.
                    if col.server_default is not None and getattr(col.server_default, "arg", None) is not None:
                        default = f"'{col.server_default.arg.text}'" if hasattr(col.server_default.arg, "text") else f"'{col.server_default.arg}'"
                    else:
                        default = _sqlite_default_literal(col)
                    if default:
                        clause += f" NOT NULL DEFAULT {default}"
                    # sinon : colonne ajoutée sans NOT NULL, par prudence

                conn.execute(text(clause))
                print(f"[migration] colonne ajoutée : {table.name}.{col.name}")


def init_db() -> None:
    SQLModel.metadata.create_all(engine)
    _migrate_sqlite_schema()
    _dater_terminees_sans_date()
    _retirer_couleur_braise()


def _dater_terminees_sans_date() -> None:
    """Donne une date de fin aux notasks/lignes terminées qui n'en ont pas
    (cochées avant l'ajout de checked_at, ou par un chemin qui ne posait pas
    done_at). Datées « maintenant » : elles restent donc encore 7 jours dans
    la colonne « terminées » au lieu d'en disparaître d'un coup au
    déploiement. Idempotent : ne touche que les lignes sans date."""
    if not DATABASE_URL.startswith("sqlite"):
        return
    from sqlalchemy import text
    with engine.begin() as cx:
        cx.execute(text("UPDATE noteitem SET checked_at = CURRENT_TIMESTAMP "
                        "WHERE checked = 1 AND checked_at IS NULL"))
        cx.execute(text("UPDATE note SET done_at = CURRENT_TIMESTAMP "
                        "WHERE done = 1 AND done_at IS NULL"))


def get_session():
    with Session(engine) as session:
        yield session


def _retirer_couleur_braise() -> None:
    """0.9307 : la couleur animée « braise » (0.9305-0.9306) a été retirée. Ce
    qui la portait passe en rouge : sinon le serveur refuserait tout
    enregistrement de ces notasks (« Couleur inconnue »). Idempotent."""
    if not DATABASE_URL.startswith("sqlite"):
        return
    from sqlalchemy import text
    with engine.begin() as cx:
        for table in ("note", "noteversion", "label"):
            cx.execute(text(f"UPDATE {table} SET color = 'red' WHERE color = 'braise'"))
