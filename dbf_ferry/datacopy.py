"""Sema/tablo secerek iki PostgreSQL veritabani arasinda VERI aktarimi.

Tablolar COPY ile dogrudan kaynaktan hedefe akitilir; diske dokum yazilmaz.
Kurallar:
  * Kaynak salt okunurdur; tum tablolar ayni anlik goruntuden (snapshot) okunur.
  * Hedefte var olan tablonun yapisi degismez, var olan satir silinmez/guncellenmez.
  * Hedefte olmayan tablo kaynaktaki yapisiyla olusturulur (bkz. structure.py).
  * Her tablo tek transaction'dir: ya tamami yazilir ya hicbiri.
  * Sifreler yalnizca bellekte tutulur, diske ve loglara yazilmaz.
"""

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import psycopg
from psycopg import sql

from . import structure
from .events import (ERROR, EventBus, INFO, Interrupted, OK, PLAN, PROGRESS,
                     RESULT, STAGE, WARN)
from .sshx import human_bytes

LAST_FILE = "transfer.json"
JOB_TYPE = "table_transfer"
DEFAULTS_TYPE = "apply_defaults"
OBJECTS_TYPE = "copy_objects"
MAX_WORKERS = 8

KINDS = [
    {"key": "table", "label": "Tablo", "transfer": True},
    {"key": "default", "label": "Default Değerler", "transfer": True},
    {"key": "view", "label": "Görünüm (View)", "transfer": True},
    {"key": "matview", "label": "Materialized View", "transfer": True},
    {"key": "sequence", "label": "Sequence", "transfer": True},
    {"key": "function", "label": "Fonksiyon", "transfer": True},
]
_OBJECT_KINDS = ("view", "matview", "sequence", "function")


class TransferError(RuntimeError):
    pass


def pg_message(exc):
    """Sunucu hatasini tek satirda, varsa ayrintisiyla dondurur."""
    diag = getattr(exc, "diag", None)
    text = (diag.message_primary if diag else None) or str(exc)
    if diag and diag.message_detail:
        text += " (%s)" % diag.message_detail
    return " ".join(text.split())


def create_message(exc):
    """Olusturma hatasi eksik bir nesneden kaynaklaniyorsa ne yapilacagini da soyler."""
    hint = {"42883": "önce Fonksiyon türünden aktarın", "42P01": "önce bağlı olduğu tabloyu veya view'i aktarın",
            "42704": "önce bağlı olduğu tabloyu veya tipi aktarın"}.get(getattr(exc, "sqlstate", None))
    return pg_message(exc) + (" — hedefte eksik; %s" % hint if hint else "")


# --------------------------------------------------------------- baglantilar


class Endpoint(object):
    def __init__(self, data):
        self.host = str(data.get("host") or "").strip()
        self.dbname = str(data.get("dbname") or "").strip()
        self.user = str(data.get("user") or "").strip()
        self.password = str(data.get("password") or "")
        try:
            self.port = int(data.get("port") or 5432)
        except (TypeError, ValueError):
            raise TransferError("Port sayi olmali")
        if not (self.host and self.dbname and self.user):
            raise TransferError("Sunucu, veritabani ve kullanici zorunlu")

    def safe(self):
        return {"host": self.host, "port": self.port, "dbname": self.dbname, "user": self.user}

    def label(self):
        return "%s@%s:%d/%s" % (self.user, self.host, self.port, self.dbname)

    def connect(self, autocommit=False):
        try:
            conn = psycopg.connect(
                host=self.host, port=self.port, dbname=self.dbname, user=self.user,
                password=self.password, connect_timeout=8, client_encoding="UTF8",
                application_name="DBFerry", autocommit=True, prepare_threshold=None)
        except psycopg.Error as exc:
            raise TransferError("%s baglantisi kurulamadi: %s" % (self.label(), pg_message(exc)))
        # row_security=off: satir gizleyen bir politika varsa eksik okumak yerine hata verir.
        settings = {"DateStyle": "ISO, YMD", "IntervalStyle": "postgres", "extra_float_digits": "3",
                    "row_security": "off", "statement_timeout": "0", "lock_timeout": "30s",
                    "idle_in_transaction_session_timeout": "0"}
        try:                                # tek gidis donus
            conn.execute("SELECT set_config(k, v, false) FROM unnest(%s::text[], %s::text[]) x(k, v)",
                         (list(settings), list(settings.values())))
            conn.autocommit = autocommit
        except BaseException:
            conn.close()
            raise
        return conn


def open_pair(source, target):
    """Iki tarafa ayni anda baglanir; biri basarisizsa digerini de kapatir."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(e.connect, True) for e in (source, target)]
    if any(f.exception() for f in futures):
        for f in futures:
            if not f.exception():
                f.result().close()
    return [f.result() for f in futures]


class Sessions(object):
    """Acilan ekranlarin baglanti bilgileri; yalnizca surec bellegindedir."""

    def __init__(self, data_dir):
        self.path = os.path.join(data_dir, LAST_FILE)
        self._items = {}
        self._lock = threading.Lock()

    def open(self, role, data):
        if role not in ("source", "target"):
            raise TransferError("Gecersiz baglanti rolu")
        ep = Endpoint(data)
        with ep.connect(autocommit=True) as conn:
            version = conn.execute("SHOW server_version").fetchone()[0]
            schemas = list_schemas(conn)
        sid = os.urandom(16).hex()
        with self._lock:
            self._items[sid] = ep
            last = self.last()
            last[role] = ep.safe()
            with open(self.path, "w", encoding="utf-8") as fh:
                json.dump(last, fh, indent=2, ensure_ascii=False)
        return {"id": sid, "version": version, "schemas": schemas, "label": ep.label()}

    def close(self, sid):
        """Baglanti bilgisini (sifre dahil) bellekten siler."""
        with self._lock:
            self._items.pop(sid or "", None)

    def get(self, sid):
        ep = self._items.get(sid or "")
        if ep is None:
            raise TransferError("Baglanti bulunamadi, yeniden baglanin")
        return ep

    def last(self):
        """Son kullanilan baglanti alanlari (sifresiz)."""
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}


NO_KEY = "Hedef dolu ve benzersiz anahtar yok; satırlar mükerrer olurdu"


# ------------------------------------------------------------------ katalog


def list_schemas(conn):
    rows = conn.execute("""
        SELECT n.nspname, has_schema_privilege(n.oid, 'USAGE'),
               (SELECT count(*) FROM pg_class c WHERE c.relnamespace = n.oid
                 AND c.relkind IN ('r','p') AND NOT c.relispartition)
        FROM pg_namespace n
        WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
        ORDER BY 1""").fetchall()
    return [{"name": r[0], "usable": r[1], "tables": r[2]} for r in rows]


def list_objects(conn, schema, kind, names=None):
    """names verilirse yalnizca o tablolar okunur."""
    if kind == "default":
        return list_defaults(conn, schema)
    if kind in _OBJECT_KINDS:
        return structure.list_named(conn, schema, kind)
    if kind != "table":
        raise TransferError("Bilinmeyen tur: %s" % kind)
    # Boyut katalogdaki sayfa sayisindan gelir: pg_total_relation_size her tablonun dosyalarini
    # diskte tek tek olcer ve cok tablolu semada listeyi saniyelerce bekletir. Katalogda sayisi
    # olmayan (hic ANALYZE edilmemis ya da bos) tabloda yalnizca ana dosya olculur.
    rows = conn.execute("""
        WITH tab AS MATERIALIZED (
            SELECT c.oid, c.relname, c.relkind, c.reltuples, c.relnamespace
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %(schema)s AND c.relkind IN ('r','p') AND NOT c.relispartition
              AND (%(names)s::text[] IS NULL OR c.relname = ANY(%(names)s::text[]))
        ), leaf AS MATERIALIZED (
            SELECT oid AS root, oid FROM tab WHERE relkind = 'r'
            UNION ALL
            SELECT tab.oid, p.relid FROM tab CROSS JOIN LATERAL pg_partition_tree(tab.oid) p
            WHERE tab.relkind = 'p' AND p.isleaf AND p.relid <> tab.oid
        ), idx AS (
            SELECT i.indrelid, sum(greatest(x.relpages, 0)) AS pages
            FROM pg_index i JOIN pg_class x ON x.oid = i.indexrelid GROUP BY i.indrelid
        ), stat AS (
            SELECT leaf.root, sum(greatest(c.reltuples, 0)) AS tuples,
                   sum(pg_stat_get_live_tuples(c.oid)) AS live,
                   sum(CASE WHEN c.relpages > 0 THEN c.relpages::bigint * bs.size
                            ELSE coalesce(pg_relation_size(c.oid), 0) END) AS main,
                   sum((coalesce(i.pages, 0) + coalesce(greatest(o.relpages, 0), 0)
                        + coalesce(oi.pages, 0)) * bs.size) AS extra
            FROM leaf JOIN pg_class c ON c.oid = leaf.oid
            CROSS JOIN (SELECT current_setting('block_size')::bigint AS size) bs
            LEFT JOIN idx i ON i.indrelid = c.oid
            LEFT JOIN pg_class o ON o.oid = c.reltoastrelid AND c.reltoastrelid <> 0
            LEFT JOIN idx oi ON oi.indrelid = o.oid
            GROUP BY leaf.root
        )
        SELECT tab.oid, tab.relname, tab.relkind::text,
               -- reltuples yalnizca ANALYZE ile yenilenir; canli sayac yeni aktarimi da gosterir
               greatest(tab.reltuples::bigint, s.tuples::bigint, s.live::bigint, 0),
               coalesce(s.main + s.extra, 0)::bigint,
               has_schema_privilege(tab.relnamespace, 'USAGE') AND has_table_privilege(tab.oid, 'SELECT'),
               has_schema_privilege(tab.relnamespace, 'USAGE') AND has_table_privilege(tab.oid, 'INSERT'),
               coalesce(s.main, 0)::bigint
        FROM tab LEFT JOIN stat s ON s.root = tab.oid
        ORDER BY tab.relname""", {"schema": schema, "names": names}).fetchall()
    return [{"oid": r[0], "name": r[1], "relkind": r[2],
             # Istatistik 0 diyor ama dosya dolu: sayi bilinmiyor (-1), "bos" gosterme
             "rows": -1 if not r[3] and r[7] else r[3], "bytes": r[4],
             "can_select": r[5], "can_insert": r[6],
             # Olculen dosyasi 0 bayt: kesin bos (bolumler baska sunucuda olabilir, onlar haric)
             "empty": r[2] == "r" and not r[7]} for r in rows]


def _columns(conn, schema, names=None):
    out = {}
    for r in conn.execute("""
        SELECT a.attrelid, a.attname, a.atttypid, format_type(a.atttypid, a.atttypmod),
               a.attnotnull, a.atthasdef OR a.attidentity <> '', a.attgenerated <> '',
               t.typnamespace = 'pg_catalog'::regnamespace AND t.typname !~ '^_?reg'
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_type t ON t.oid = a.atttypid
        WHERE c.relnamespace = (SELECT oid FROM pg_namespace WHERE nspname = %s)
          AND (%s::text[] IS NULL OR c.relname = ANY(%s::text[]))
          AND c.relkind IN ('r','p') AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attrelid, a.attnum""", (schema, names, names)):
        out.setdefault(r[0], {})[r[1]] = {
            "typid": r[2], "type": r[3], "notnull": r[4], "default": r[5],
            "generated": r[6], "builtin": r[7]}
    return out


def _keys(conn, schema):
    """Mukerrer satiri kesin engelleyen anahtarlar (NOT NULL, kosulsuz, unique)."""
    out = {}
    for relid, cols in conn.execute("""
        SELECT i.indrelid, array_agg(a.attname::text)
        FROM pg_index i
        JOIN pg_class c ON c.oid = i.indrelid
        JOIN pg_attribute a ON a.attrelid = i.indrelid
             AND a.attnum = ANY((i.indkey::int2[])[0:i.indnkeyatts - 1])
        WHERE c.relnamespace = (SELECT oid FROM pg_namespace WHERE nspname = %s)
          AND i.indisunique AND i.indisvalid AND i.indimmediate
          AND i.indpred IS NULL AND i.indexprs IS NULL
        GROUP BY i.indexrelid, i.indrelid HAVING bool_and(a.attnotnull)""", (schema,)):
        out.setdefault(relid, []).append(cols)
    return out


def _foreign_keys(conn, schema):
    """{tablo: {bagli oldugu tablo oid: ad}}"""
    out = {}
    for child, parent, name in conn.execute("""
        SELECT c.conrelid, c.confrelid, c.confrelid::regclass::text
        FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid
        WHERE c.contype = 'f' AND c.conrelid <> c.confrelid
          AND t.relnamespace = (SELECT oid FROM pg_namespace WHERE nspname = %s)""", (schema,)):
        out.setdefault(child, {})[parent] = name
    return out


def _trigger_tables(conn, schema):
    return {r[0] for r in conn.execute("""
        SELECT DISTINCT t.tgrelid FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
        WHERE NOT t.tgisinternal AND t.tgenabled <> 'D'
          AND c.relnamespace = (SELECT oid FROM pg_namespace WHERE nspname = %s)""", (schema,))}


def _filled_tables(conn, schema, names, endpoint=None):
    """En az bir satiri olan tablolar. Istatistige guvenmez, her tabloya gercekten bakar.

    Tablo basina bir gidis donus yerine toplu sorulur; gruplar ayni anda tutulan kilit
    sayisini sinirlar. endpoint verilirse cok tabloda is dort baglantiya bolunur.
    """
    if endpoint and len(names) > 300:
        def share(part):
            with endpoint.connect(True) as extra:
                return _filled_tables(extra, schema, part)
        with ThreadPoolExecutor(max_workers=4) as pool:
            return set().union(*pool.map(share, [names[k::4] for k in range(4)]))
    filled = set()
    for n in range(0, len(names), 100):
        part = names[n:n + 100]
        filled.update(part[r[0]] for r in conn.execute(sql.SQL(" UNION ALL ").join(
            sql.SQL("SELECT {} WHERE EXISTS (SELECT 1 FROM {})").format(
                sql.Literal(i), sql.Identifier(schema, name)) for i, name in enumerate(part))))
    return filled


def compare(src, dst, src_schema, dst_schema, names=None, endpoint=None):
    """Kaynak tablolari hedefle eslestirir; her tablo icin durum ve aktarim bilgisi.

    names verilirse yalnizca o tablolar okunur ve hedefin dolu olup olmadigina
    bakilmaz: aktarim buna her tabloda, kopyalama aninda kendisi bakar.
    """
    def read_source():
        return list_objects(src, src_schema, "table", names), _columns(src, src_schema, names)

    def read_target():
        return ({t["name"]: t for t in list_objects(dst, dst_schema, "table", names)},
                _columns(dst, dst_schema, names), _keys(dst, dst_schema),
                _foreign_keys(dst, dst_schema), _trigger_tables(dst, dst_schema))

    with ThreadPoolExecutor(max_workers=2) as pool:
        left, right = pool.submit(read_source), pool.submit(read_target)
        src_tables, src_cols = left.result()
        dst_tables, dst_cols, keys, fks, triggers = right.result()
    matched = []
    missing = [s["name"] for s in src_tables if s["name"] not in dst_tables and s["can_select"]]
    plans = structure.plan_tables(src, dst, src_schema, dst_schema, missing,
                                  list_defaults(src, src_schema, missing) if missing else [])

    result = []
    for s in src_tables:
        item = {"name": s["name"], "rows": s["rows"], "bytes": s["bytes"],
                "relkind": s["relkind"], "status": "ready", "reason": "", "notes": []}
        result.append(item)

        def block(reason):
            item["status"], item["reason"] = "blocked", reason

        t = dst_tables.get(s["name"])
        if not s["can_select"]:
            block("Kaynakta okuma (SELECT) yetkisi yok")
            continue
        if t is None:
            plan = plans[s["name"]]
            item["notes"] = plan["notes"]
            if plan["error"]:
                block(plan["error"])
            else:
                item.update(status="create", columns=plan["columns"], binary=plan["binary"],
                            ddl=plan["ddl"], parents={}, target_oid="yeni:" + s["name"])
            continue
        if not (t["can_insert"] and t["can_select"]):
            block("Hedefte SELECT/INSERT yetkisi yok")
            continue

        sc, tc = src_cols.get(s["oid"], {}), dst_cols.get(t["oid"], {})
        lost = [c for c, m in sc.items() if c not in tc and not m["generated"]]
        if lost:
            block("Hedefte eksik sütun: %s" % ", ".join(lost))
            continue
        needed = [c for c, m in tc.items() if c not in sc and m["notnull"]
                  and not m["default"] and not m["generated"]]
        if needed:
            block("Kaynakta olmayan zorunlu sütun: %s" % ", ".join(needed))
            continue
        cols = [c for c, m in tc.items() if c in sc and not m["generated"]]
        if not cols:
            block("Ortak sütun yok")
            continue

        differ = ["%s (%s → %s)" % (c, sc[c]["type"], tc[c]["type"])
                  for c in cols if sc[c]["type"] != tc[c]["type"]
                  and (sc[c]["builtin"] or tc[c]["builtin"])]
        if differ:
            item["notes"].append("Tip farkı, değer yuvarlanabilir: %s" % ", ".join(differ))
        if t["oid"] in triggers:
            item["notes"].append("Hedefte tetikleyici (trigger) var, aktarımda çalışır")

        item["parents"] = fks.get(t["oid"], {})
        item["target_oid"] = t["oid"]
        item["columns"] = cols
        item["binary"] = all(sc[c]["builtin"] and tc[c]["builtin"]
                             and sc[c]["typid"] == tc[c]["typid"] for c in cols)
        matched.append((item, any(set(k) <= set(cols) for k in keys.get(t["oid"], []))))

    if names is not None:
        for item, has_key in matched:
            item["has_key"] = has_key
        return result
    filled = _filled_tables(dst, dst_schema, [
        i["name"] for i, _ in matched if not dst_tables[i["name"]]["empty"]], endpoint)
    for item, has_key in matched:
        item["target_has_rows"] = item["name"] in filled
        if item["target_has_rows"] and has_key:
            item["status"] = "merge"
        elif item["target_has_rows"]:
            item.update(status="blocked", reason=NO_KEY)
    return result


def list_defaults(conn, schema, names=None):
    """Default degeri dolu kolonlar (identity ve generated kolonlar default sayilmaz).

    search_path semaya ayarlanir: o semadaki sequence/tip/fonksiyon adlari onsuz yazilir,
    boylece ifade hedefte hedef semanin nesnelerine baglanir ve dogrudan karsilastirilabilir.
    """
    conn.execute("SELECT set_config('search_path', quote_ident(%s), false)", (schema,))
    rows = conn.execute("""
        SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod),
               pg_get_expr(d.adbin, d.adrelid),
               ARRAY(SELECT json_build_object('ref', s.oid::regclass::text, 'name', s.relname,
                              'local', s.relnamespace = c.relnamespace,
                              'type', format_type(q.seqtypid, NULL), 'increment', q.seqincrement,
                              'min', q.seqmin, 'max', q.seqmax, 'start', q.seqstart,
                              'cache', q.seqcache, 'cycle', q.seqcycle,
                              'owned', EXISTS (SELECT 1 FROM pg_depend o
                                 WHERE o.classid = 'pg_class'::regclass AND o.objid = s.oid
                                   AND o.refclassid = 'pg_class'::regclass AND o.deptype = 'a'
                                   AND o.refobjid = c.oid AND o.refobjsubid = a.attnum))
                       FROM pg_depend p
                       JOIN pg_class s ON s.oid = p.refobjid AND s.relkind = 'S'
                       JOIN pg_sequence q ON q.seqrelid = s.oid
                      WHERE p.classid = 'pg_attrdef'::regclass AND p.objid = d.oid
                        AND p.refclassid = 'pg_class'::regclass)
        FROM pg_attrdef d
        JOIN pg_class c ON c.oid = d.adrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_attribute a ON a.attrelid = d.adrelid AND a.attnum = d.adnum
        WHERE n.nspname = %s AND c.relkind IN ('r','p') AND NOT c.relispartition
          AND (%s::text[] IS NULL OR c.relname = ANY(%s::text[]))
          AND a.attgenerated = '' AND NOT a.attisdropped
        ORDER BY c.relname, a.attnum""", (schema, names, names)).fetchall()
    return [{"name": "%s.%s" % (r[0], r[1]), "table": r[0], "column": r[1], "type": r[2],
             "value": r[3], "sequences": r[4]} for r in rows]


def compare_defaults(src, dst, src_schema, dst_schema):
    """Kaynaktaki default degerleri hedefteki ayni tablo ve kolonla karsilastirir."""
    items = list_defaults(src, src_schema)
    current = {(d["table"], d["column"]): d["value"] for d in list_defaults(dst, dst_schema)}
    tables = {r[0]: (r[1], r[2]) for r in dst.execute("""
        SELECT c.relname, c.oid, pg_has_role(c.relowner, 'USAGE')
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relkind IN ('r','p') AND NOT c.relispartition""", (dst_schema,))}
    columns = {(r[0], r[1]): (r[2], r[3]) for r in dst.execute("""
        SELECT a.attrelid, a.attname, format_type(a.atttypid, a.atttypmod),
               a.attidentity <> '' OR a.attgenerated <> ''
        FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relkind IN ('r','p') AND a.attnum > 0 AND NOT a.attisdropped""",
        (dst_schema,))}
    can_create = dst.execute("SELECT has_schema_privilege(%s, 'CREATE')", (dst_schema,)).fetchone()[0]
    absent = structure.missing_sequences(dst, items)
    for item in items:
        item.update(status="blocked", reason="", notes=[], target_value=None, create=[])
        table = tables.get(item["table"])
        column = columns.get((table[0], item["column"])) if table else None
        if table is None:
            item["reason"] = "Hedefte bu tablo yok"
            continue
        if column is None:
            item["reason"] = "Hedefte bu kolon yok"
            continue
        item["target_oid"] = table[0]
        item["target_value"] = current.get((item["table"], item["column"]))
        if column[0] != item["type"]:
            item["notes"].append("Tip farkı: %s → %s" % (item["type"], column[0]))
        missing = [s for s in item["sequences"] if s["ref"] in absent]
        names = ", ".join(s["ref"] for s in missing)
        if column[1]:
            item["reason"] = "Hedefte kolon identity veya hesaplanan; default verilemez"
        elif item["target_value"] == item["value"]:
            item["status"] = "same"
        elif not table[1]:
            item["reason"] = "Yetki yok: hedef kullanıcı bu tablonun sahibi değil"
        elif missing and not all(s["local"] for s in missing):
            item["reason"] = "Hedefte sequence yok (başka şemada): %s" % names
        elif missing and not can_create:
            item["reason"] = "Hedefte sequence yok, şemada oluşturma (CREATE) yetkisi de yok: %s" % names
        else:
            if missing:
                item["create"] = missing
                item["notes"].append("Hedefte sequence yok, oluşturulacak: %s" % names)
            item["status"] = "ready" if item["target_value"] is None else "replace"
    return items


def compare_kind(kind, src, dst, src_schema, dst_schema, endpoint=None):
    """Ekran icin karsilastirma; calistirilacak ifadeler istemciye gonderilmez."""
    if kind == "default":
        items = compare_defaults(src, dst, src_schema, dst_schema)
    elif kind in _OBJECT_KINDS:
        items = structure.compare_objects(src, dst, src_schema, dst_schema, kind)
    else:
        items = compare(src, dst, src_schema, dst_schema, endpoint=endpoint)
    return [{k: v for k, v in i.items() if k not in ("ddl", "sql")} for i in items]


def dependency_levels(items):
    """Yabanci anahtara gore siralar: ust tablolar once. Dongudekiler son gruptadir."""
    left = {i["target_oid"]: i for i in items}
    levels = []
    while left:
        ready = [i for i in left.values() if not any(p in left for p in i["parents"])]
        cyclic = not ready
        if cyclic:
            ready = list(left.values())
        ready.sort(key=lambda i: -i["bytes"])
        levels.append((ready, cyclic))
        for i in ready:
            del left[i["target_oid"]]
    return levels


# ----------------------------------------------------------------------- is


class TransferSpec(object):

    def __init__(self, data, sessions):
        self.kind = str(data.get("kind") or "table")
        if self.kind not in [k["key"] for k in KINDS]:
            raise TransferError("Bilinmeyen tur: %s" % self.kind)
        self.type = {"table": JOB_TYPE, "default": DEFAULTS_TYPE}.get(self.kind, OBJECTS_TYPE)
        self.source = sessions.get(data.get("source_id"))
        self.target = sessions.get(data.get("target_id"))
        self.source_schema = str(data.get("source_schema") or "")
        self.target_schema = str(data.get("target_schema") or "")
        self.tables = list(dict.fromkeys(str(t) for t in data.get("tables") or []))
        try:
            self.workers = max(1, min(MAX_WORKERS, int(data.get("workers") or 4)))
        except (TypeError, ValueError):
            raise TransferError("Paralel sayisi gecersiz")
        last = str(data.get("sequence_last") or "").strip()
        if last and not (last.isascii() and last.isdigit() and 1 <= int(last) < 2 ** 63):
            raise TransferError("Sequence last value 1 veya daha büyük bir tam sayı olmalı")
        self.sequence_last = int(last) if last else None
        if not (self.source_schema and self.target_schema):
            raise TransferError("Kaynak ve hedef sema secin")
        if not self.tables:
            raise TransferError("Listeden en az bir kayit secin")

    def safe(self):
        return {"type": self.type, "kind": self.kind, "source": self.source.safe(), "target": self.target.safe(),
                "source_schema": self.source_schema, "target_schema": self.target_schema,
                "tables": self.tables, "workers": self.workers}


def _same_database(src, dst):
    """Farkli adres yazilsa da ayni veritabanina mi baglaniyoruz?"""
    probe = """SELECT current_database(), (SELECT oid FROM pg_database WHERE datname = current_database()),
                      inet_server_port(), pg_postmaster_start_time()"""
    return src.execute(probe).fetchone() == dst.execute(probe).fetchone()


class TransferJob(object):
    """Registry/SSE ile uyumlu, tablo verisi aktaran is."""

    def __init__(self, spec, store):
        self.id = time.strftime("%H%M%S") + "-" + os.urandom(2).hex()
        self.spec = spec
        self.store = store
        self.title = "Tablo Verisi Aktarımı"
        self.bus = EventBus()
        self.status = "hazir"
        self.started_at = self.finished_at = None
        self.stage = self.summary_text = self.error = ""
        self.result = {}
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._conns = set()
        self._idle = []             # tablolar arasi yeniden kullanilan (kaynak, hedef) ciftleri
        self._bytes = 0
        self._total = 1
        self._broken_keys = 0

    def emit(self, level, message, **extra):
        return self.bus.publish(level, message, **extra)

    def to_dict(self):
        return {"id": self.id, "title": self.title, "status": self.status, "stage": self.stage,
                "started_at": self.started_at, "finished_at": self.finished_at,
                "summary": self.summary_text, "error": self.error, "result": self.result,
                "spec": self.spec.safe(), "plan": []}

    def cancel(self):
        self._cancel.set()
        self.emit(WARN, "İptal isteği alındı; yarım kalan tablolar geri alınıyor")
        with self._lock:
            conns = list(self._conns)
        for conn in conns:
            try:
                conn.cancel()
            except psycopg.Error:
                pass

    def _check(self):
        if self._cancel.is_set():
            raise Interrupted("İşlem kullanıcı tarafından iptal edildi")

    def run_async(self):
        self.status = "calisiyor"
        self.started_at = time.time()
        threading.Thread(target=self.run, daemon=True).start()

    def _open(self, endpoint, autocommit=False):
        conn = endpoint.connect(autocommit)
        with self._lock:
            self._conns.add(conn)
        return conn

    def _close(self, conn):
        with self._lock:
            self._conns.discard(conn)
        conn.close()

    # -- akis ---------------------------------------------------------------

    def run(self):
        self.started_at = self.started_at or time.time()
        try:
            self._run()
        except Interrupted as exc:
            self.status, self.error = "iptal", str(exc)
        except Exception as exc:
            if self._cancel.is_set():
                self.status, self.error = "iptal", "İşlem kullanıcı tarafından iptal edildi"
            else:
                self.status, self.error = "hata", pg_message(exc)
        self.finished_at = time.time()
        if self.error:
            self.summary_text = self.error
            self.emit(WARN if self.status == "iptal" else ERROR, self.error)
        try:
            self.store.append_history(self)
        except OSError as exc:
            self.emit(WARN, "Geçmiş yazılamadı: %s" % exc)
        self.emit(RESULT, self.summary_text, status=self.status, result=self.result)

    def _run(self):
        s = self.spec
        self.emit(STAGE, "Bağlantı ve ön kontrol")
        self.emit(INFO, "Kaynak: %s · şema %s" % (s.source.label(), s.source_schema))
        self.emit(INFO, "Hedef : %s · şema %s" % (s.target.label(), s.target_schema))
        src = self._open(s.source)
        dst = None
        try:
            src.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            snapshot = src.execute("SELECT pg_export_snapshot()").fetchone()[0]
            dst = self._open(s.target, autocommit=True)
            if s.source_schema == s.target_schema and _same_database(src, dst):
                raise TransferError("Kaynak ve hedef aynı şema olamaz")
            self.emit(INFO, "%d tablo denetleniyor: yapı, anahtar ve yetkiler" % len(s.tables))
            started = time.time()
            found = {i["name"]: i for i in compare(
                src, dst, s.source_schema, s.target_schema, s.tables)}
            self._check()
            self.emit(OK, "Ön kontrol bitti (%.1f sn)" % (time.time() - started))
            items = self._select(found)
            self._total = max(1, sum(i["bytes"] for i in items))
            levels = dependency_levels(items)
            self.emit(PLAN, "%d tablo, yaklaşık %s, %d paralel aktarım" % (
                len(items), human_bytes(sum(i["bytes"] for i in items)), s.workers))
            new = [i for i in items if i["status"] == "create"]
            if new:
                self.emit(STAGE, "Yeni tablolar için hazırlık")
                self._prepare(dst, new)
            self.emit(STAGE, "Veri aktarımı")
            for level, cyclic in levels:
                if cyclic and len(level) > 1:
                    self.emit(WARN, "Birbirine bağlı tablolar (döngüsel yabancı anahtar): %s"
                              % ", ".join(i["name"] for i in level))
                with ThreadPoolExecutor(max_workers=s.workers) as pool:
                    futures = [pool.submit(self._table, i, snapshot) for i in level]
                    for f in as_completed(futures):
                        f.result()
                self._check()
            new = [i for i in new if self.result[i["name"]]["state"] == "done"]
            if any(i["ddl"]["foreign"] for i in new):
                self.emit(STAGE, "Yabancı anahtarlar")
                self._foreign_keys(dst, new)
            self.emit(STAGE, "Otomatik numara (sequence) düzeltmesi")
            self._sync_sequences(dst, [i for i in items if self.result[i["name"]]["state"] == "done"])
        finally:
            for conn in (src, dst, *(c for pair in self._idle for c in pair)):
                if conn is not None:
                    self._close(conn)
            self._idle = []
        self._report()

    def _select(self, found):
        items = []
        for name in self.spec.tables:
            item = found.get(name)
            reason = "Kaynakta bulunamadı" if item is None else item["reason"]
            if reason:
                self._record(name, "failed", error=reason)
            else:
                items.append(item)
        chosen = {i["target_oid"] for i in items}
        for i in items:
            for note in i["notes"]:
                self.emit(WARN, "%s: %s" % (i["name"], note))
            outside = [n for oid, n in i["parents"].items() if oid not in chosen]
            if outside:
                self.emit(WARN, "%s, seçilmeyen şu tablolara bağlı: %s. Karşılığı hedefte yoksa "
                                "bu tablo aktarılamaz." % (i["name"], ", ".join(outside)))
        return items

    def _prepare(self, dst, items):
        """Birden cok tablonun paylasabilecegi tip ve sequence'leri onceden olusturur."""
        s = self.spec
        structure.set_target_path(dst, s.source_schema, s.target_schema)
        todo = {}
        for i in items:
            for name, labels in i["ddl"]["types"]:
                todo["tip " + name] = structure.create_enum_sql(s.target_schema, name, labels)
            for seq in i["ddl"]["shared"]:
                todo["sequence " + seq["name"]] = structure.create_sequence_sql(s.target_schema, seq)
        self.emit(INFO, "%d tablo oluşturulacak: %s" % (len(items), ", ".join(i["name"] for i in items)))
        for label, statement in todo.items():
            try:
                dst.execute(statement)
                self.emit(OK, "%s oluşturuldu" % label)
            except psycopg.Error as exc:
                self.emit(WARN, "%s oluşturulamadı: %s" % (label, pg_message(exc)))

    def _foreign_keys(self, dst, items):
        """Veriler yuklendikten sonra eklenir; boylece tablo sirasi onemsizdir."""
        added = 0
        for i in items:
            for name, parent, statement in i["ddl"]["foreign"]:
                self._check()
                try:
                    dst.execute(statement)
                    added += 1
                except psycopg.Error as exc:
                    self._broken_keys += 1
                    self.emit(ERROR, "%s: %s yabancı anahtarı (→ %s) eklenemedi: %s" % (
                        i["name"], name, parent, pg_message(exc)))
        if added:
            self.emit(OK, "%d yabancı anahtar eklendi" % added)

    def _record(self, name, state, **data):
        data.update(table=name, state=state)
        with self._lock:
            self.result[name] = data
        if state == "failed":
            self.emit(ERROR, "%s aktarılamadı: %s" % (name, data["error"]), row=data)
        elif state == "running":
            self.emit(INFO, "%s aktarılıyor" % name, row=data)
        else:
            extra = " · %d satır hedefte zaten vardı, dokunulmadı" % data["skipped"] if data["skipped"] else ""
            self.emit(OK, "%s: %s%d satır eklendi%s (%.1f sn)" % (
                name, "tablo oluşturuldu, " if data.get("created") else "", data["inserted"], extra, data["seconds"]), row=data)

    def _table(self, item, snapshot):
        if self._cancel.is_set():
            return
        name, started = item["name"], time.time()
        self._record(name, "running")
        src = dst = None
        try:
            with self._lock:
                src, dst = self._idle.pop() if self._idle else (None, None)
            if src is None:
                src = self._open(self.spec.source)
                dst = self._open(self.spec.target)
            src.execute(sql.SQL("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY; "
                                "SET TRANSACTION SNAPSHOT {}").format(sql.Literal(snapshot)))
            ddl = item.get("ddl")
            if ddl:                 # olusturma, veri ve index'ler tek islem: yarim tablo kalmaz
                structure.set_target_path(dst, self.spec.source_schema, self.spec.target_schema)
                structure.create_table(dst, self.spec.target_schema, name, ddl)
            read, inserted = self._copy(src, dst, item)
            if ddl:
                if ddl["after"]:
                    self.emit(INFO, "%s: anahtar ve index'ler oluşturuluyor" % name)
                for statement in ddl["after"]:
                    self._check()
                    dst.execute(statement)
                item["target_oid"] = dst.execute("SELECT %s::regclass::oid", (
                    sql.Identifier(self.spec.target_schema, name).as_string(dst),)).fetchone()[0]
            self._check()
            dst.commit()
            src.rollback()              # okuma kilitleri tablolar boyunca birikmesin
            if ddl:
                dst.execute("RESET search_path")
                dst.commit()
        except Exception as exc:
            if self._cancel.is_set():
                self._record(name, "failed", error="İptal edildi, bu tablo geri alındı")
            else:
                self._record(name, "failed", error=(create_message if item.get("ddl") else pg_message)(exc))
        else:
            self._record(name, "done", read=read, inserted=inserted, skipped=read - inserted,
                         created=1 if item.get("ddl") else 0,
                         seconds=time.time() - started)
            with self._lock:
                self._idle.append((src, dst))
            src = dst = None
        finally:                        # hata alan baglanti yeniden kullanilmaz
            for conn in (src, dst):
                if conn is not None:
                    self._close(conn)

    def _copy(self, src, dst, item):
        target = sql.Identifier(self.spec.target_schema, item["name"])
        cols = sql.SQL(", ").join(sql.Identifier(c) for c in item["columns"])
        fmt = sql.SQL("BINARY" if item["binary"] else "TEXT")
        # Bolumlenmis tabloda tum bolumler, digerinde yalnizca tablonun kendisi okunur.
        only = sql.SQL("" if item["relkind"] == "p" else "ONLY ")
        out_q = sql.SQL("COPY (SELECT {} FROM {}{}) TO STDOUT (FORMAT {})").format(
            cols, only, sql.Identifier(self.spec.source_schema, item["name"]), fmt)

        # Bos tabloya dogrudan COPY en hizlisidir; doluysa gecici tablo uzerinden eklenir.
        merge = dst.execute(sql.SQL("SELECT EXISTS (SELECT 1 FROM {})").format(target)).fetchone()[0]
        if merge and not item.get("has_key"):
            raise TransferError(NO_KEY)
        into = sql.Identifier("pg_temp", "dbferry_stage") if merge else target
        if merge:
            dst.execute(sql.SQL("CREATE TEMP TABLE dbferry_stage ON COMMIT DROP AS "
                                "SELECT {} FROM {} WITH NO DATA").format(cols, target))
        in_q = sql.SQL("COPY {} ({}) FROM STDIN (FORMAT {})").format(into, cols, fmt)

        with src.cursor() as sc, dst.cursor() as dc:
            with sc.copy(out_q) as reader, dc.copy(in_q) as writer:
                pending = rows = 0
                track = {"table": item["name"], "started": time.time(), "last": time.time()}
                for chunk in reader:        # her parca bir satirdir
                    writer.write(chunk)
                    pending += len(chunk)
                    rows += 1
                    if pending >= 1 << 18:
                        self._advance(pending, rows, track)
                        pending = 0
                self._advance(pending, rows, track)
            read, written = sc.rowcount, dc.rowcount
        if read != written:
            raise TransferError("Satır sayısı tutmadı (okunan %d, yazılan %d), geri alındı" % (read, written))
        if not merge:
            return read, written
        self._check()
        self.emit(INFO, "%s: %d satır geldi, hedefte olmayanlar ekleniyor" % (item["name"], read))
        cur = dst.execute(sql.SQL(
            "INSERT INTO {} ({}) OVERRIDING SYSTEM VALUE SELECT {} FROM pg_temp.dbferry_stage "
            "ON CONFLICT DO NOTHING").format(target, cols, cols))
        return read, cur.rowcount

    def _advance(self, n, rows, track):
        """Tablo basina saniyede en cok bir ilerleme satiri yayinlar."""
        self._check()
        with self._lock:
            self._bytes += n
            done = self._bytes
        now = time.time()
        if now - track["last"] < 1.0:
            return
        track["last"] = now
        speed = int(rows / max(0.1, now - track["started"]))
        self.emit(PROGRESS, "%s: %d satır okundu · %d satır/sn · toplam %s" % (
            track["table"], rows, speed, human_bytes(done)),
            pct=min(99, int(done * 100 / self._total)),
            row={"table": track["table"], "state": "running", "read": rows, "speed": speed})

    def _sync_sequences(self, dst, items, skip=()):
        """Otomatik numaralari ileri alir; aksi halde yeni kayitlar cakisir. Geri almaz."""
        moved = 0
        names = {i["target_oid"]: i.get("table", i["name"]) for i in items}
        found = [r for r in dst.execute("""
            SELECT x.rel, a.attname, n.nspname, s.relname
            FROM (SELECT d.refobjid AS rel, d.refobjsubid AS num, d.objid AS seq
                    FROM pg_depend d
                   WHERE d.classid = 'pg_class'::regclass AND d.refclassid = 'pg_class'::regclass
                     AND d.refobjsubid > 0 AND d.deptype IN ('a','i')
                  UNION
                  SELECT ad.adrelid, ad.adnum, d.refobjid
                    FROM pg_depend d JOIN pg_attrdef ad ON ad.oid = d.objid
                   WHERE d.classid = 'pg_attrdef'::regclass AND d.refclassid = 'pg_class'::regclass) x
            JOIN pg_class s ON s.oid = x.seq AND s.relkind = 'S'
            JOIN pg_sequence q ON q.seqrelid = s.oid AND q.seqincrement > 0
            JOIN pg_namespace n ON n.oid = s.relnamespace
            JOIN pg_attribute a ON a.attrelid = x.rel AND a.attnum = x.num
            JOIN pg_type t ON t.oid = a.atttypid AND t.typname IN ('int2','int4','int8','numeric')
            WHERE x.rel = ANY(%s::oid[]) ORDER BY x.rel, a.attnum""", (list(names),)).fetchall()
            if (r[2], r[3]) not in skip] if names else []

        def read(part):
            return dst.execute(sql.SQL(" UNION ALL ").join(
                sql.SQL("SELECT {}, (SELECT max({})::bigint FROM {}), last_value, is_called FROM {}").format(
                    sql.Literal(n), sql.Identifier(col),
                    sql.Identifier(self.spec.target_schema, names[rel]), sql.Identifier(schema, seq))
                for n, (rel, col, schema, seq) in part)).fetchall()

        rows, todo = [], list(enumerate(found))
        for k in range(0, len(todo), 50):
            self._check()
            part = todo[k:k + 50]
            try:
                rows += read(part)
            except psycopg.Error:           # biri okunamiyorsa digerleri yine duzeltilir
                for one in part:
                    self._check()
                    try:
                        rows += read([one])
                    except psycopg.Error as exc:
                        self.emit(WARN, "%s.%s otomatik numarası ilerletilemedi: %s" % (
                            names[one[1][0]], one[1][1], pg_message(exc)))
        done = {}                           # ortak sequence'te en son yazilan deger
        for n, top, last, called in rows:
            rel, col, schema, seq = found[n]
            last, called = done.get((schema, seq), (last, called))
            if top is None or not (top > last or (top == last and not called)):
                continue
            try:
                dst.execute("SELECT setval(%s::regclass, %s)", (sql.Identifier(schema, seq).as_string(dst), top))
                done[(schema, seq)] = (top, True)
                moved += 1
                self.emit(INFO, "%s.%s otomatik numarası %s → %s" % (names[rel], col, last, top))
            except psycopg.Error as exc:
                self.emit(WARN, "%s.%s otomatik numarası ilerletilemedi: %s" % (
                    names[rel], col, pg_message(exc)))
        if moved:
            self.emit(OK, "%d otomatik numara aktarılan en büyük değere ilerletildi" % moved)
        else:
            self.emit(INFO, "Düzeltme gerektiren otomatik numara yok")

    def _report(self):
        rows = list(self.result.values())
        done = [r for r in rows if r["state"] == "done"]
        failed = len(rows) - len(done)
        created = sum(r["created"] for r in done)
        self.summary_text = "%d/%d tablo tamam · %d satır eklendi · %d satır zaten vardı%s%s%s" % (
            len(done), len(rows), sum(r["inserted"] for r in done), sum(r["skipped"] for r in done),
            " · %d tablo oluşturuldu" % created if created else "",
            " · %d yabancı anahtar eklenemedi" % self._broken_keys if self._broken_keys else "",
            " · %d tablo aktarılamadı" % failed if failed else "")
        self.status = "hata" if failed or self._broken_keys else "tamam"


class DefaultsJob(TransferJob):
    """Kaynaktaki kolon default degerlerini hedefe uygular; satirlara dokunmaz."""

    def __init__(self, spec, store):
        super().__init__(spec, store)
        self.title = "Default Değerleri Uygulama"

    def _run(self):
        s = self.spec
        self.emit(STAGE, "Bağlantı ve default karşılaştırması")
        self.emit(INFO, "Kaynak: %s · şema %s" % (s.source.label(), s.source_schema))
        self.emit(INFO, "Hedef : %s · şema %s" % (s.target.label(), s.target_schema))
        src = self._open(s.source, autocommit=True)
        dst = None
        try:
            dst = self._open(s.target, autocommit=True)
            if s.source_schema == s.target_schema and _same_database(src, dst):
                raise TransferError("Kaynak ve hedef aynı şema olamaz")
            found = {i["name"]: i for i in compare_defaults(src, dst, s.source_schema, s.target_schema)}
            # Ifadedeki onsuz adlar once hedef semada aranir.
            dst.execute("SELECT set_config('search_path', quote_ident(%s) || ', ' || quote_ident(%s)"
                        " || ', public', false)", (s.target_schema, s.source_schema))
            # ALTER TABLE kisa sureli tam kilit ister; bekleyip uygulamayi tikamasin.
            dst.execute("SET lock_timeout = '5s'")
            self.emit(PLAN, "%d kolon işlenecek" % len(s.tables))
            self.emit(STAGE, "Default değerler uygulanıyor")
            applied = []
            self._manual = set()            # last value'su kullanicinin yazdigi sequence'ler
            for n, name in enumerate(s.tables, 1):
                self._check()
                item = found.get(name)
                if self._apply(dst, name, item):
                    applied.append(item)
                self.emit(PROGRESS, "%d/%d kolon işlendi" % (n, len(s.tables)),
                          pct=min(99, int(n * 100 / len(s.tables))))
            linked = list({i["table"]: i for i in applied if i["sequences"]}.values())
            if linked:
                self.emit(STAGE, "Otomatik numara (sequence) düzeltmesi")
                self._sync_sequences(dst, linked, self._manual)
        finally:
            for conn in (src, dst):
                if conn is not None:
                    self._close(conn)
        rows = list(self.result.values())
        failed = sum(r["state"] == "failed" for r in rows)
        self.summary_text = "Default değerler: %d eklendi · %d değiştirildi · %d zaten aynıydı%s" % (
            sum(r.get("added", 0) for r in rows), sum(r.get("replaced", 0) for r in rows),
            sum(r.get("same", 0) for r in rows),
            " · %d kolona uygulanamadı" % failed if failed else "")
        self.status = "hata" if failed else "tamam"

    def _apply(self, dst, name, item):
        if item is None or item["status"] == "blocked":
            self._save(name, ERROR, "", error=item["reason"] if item else "Kaynakta bulunamadı")
            return False
        old, new = item["target_value"], item["value"]
        if item["status"] == "same":
            self._save(name, INFO, "zaten aynı (%s)" % new, same=1)
            return False
        try:
            created = []
            with dst.transaction():         # default verilemezse sequence de kalmaz
                for seq in item["create"]:
                    if self._create_sequence(dst, seq, item):
                        created.append(seq)
                dst.execute(sql.SQL("ALTER TABLE {} ALTER COLUMN {} SET DEFAULT {}").format(
                    sql.Identifier(self.spec.target_schema, item["table"]),
                    sql.Identifier(item["column"]), sql.SQL(new)))
        except psycopg.Error as exc:
            self._save(name, ERROR, "", error=pg_message(exc))
            return False
        for seq in created:
            last = self.spec.sequence_last
            self.emit(OK, "%s sequence oluşturuldu, last value: %s" % (
                seq["name"], last if last else "tablodaki en büyük değere göre"))
            if last:
                self._manual.add((self.spec.target_schema, seq["name"]))
            self._own_sequence(dst, seq, item)
        if old is None:
            self._save(name, OK, "default eklendi: %s" % new, added=1)
        else:
            self._save(name, OK, "default değişti: %s → %s" % (old, new), replaced=1)
        return True

    def _create_sequence(self, dst, seq, item):
        """Kaynaktaki tanimla sequence olusturur; ortak kullanilan daha once olusmus olabilir."""
        ident = sql.Identifier(self.spec.target_schema, seq["name"])
        if dst.execute("SELECT to_regclass(%s) IS NOT NULL", (ident.as_string(dst),)).fetchone()[0]:
            return False
        dst.execute(structure.create_sequence_sql(self.spec.target_schema, seq))
        # nextval, satiri ekleyen kullanicinin yetkisiyle calisir: tabloya yazabilenler
        # yeni sequence'i kullanamazsa kayit ekleyemez hale gelirdi.
        for grantee, public in dst.execute("""
            SELECT DISTINCT coalesce(r.rolname, ''), x.grantee = 0
            FROM pg_class c
            CROSS JOIN LATERAL aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) x
            LEFT JOIN pg_roles r ON r.oid = x.grantee
            WHERE c.oid = %s AND x.privilege_type = 'INSERT'""", (item["target_oid"],)).fetchall():
            dst.execute(sql.SQL("GRANT USAGE ON SEQUENCE {} TO {}").format(
                ident, sql.SQL("PUBLIC") if public else sql.Identifier(grantee)))
        if self.spec.sequence_last:
            dst.execute("SELECT setval(%s::regclass, %s)", (ident.as_string(dst), self.spec.sequence_last))
        return True

    def _own_sequence(self, dst, seq, item):
        if not seq["owned"]:
            return
        try:
            dst.execute(sql.SQL("ALTER SEQUENCE {} OWNED BY {}").format(
                sql.Identifier(self.spec.target_schema, seq["name"]),
                sql.Identifier(self.spec.target_schema, item["table"], item["column"])))
        except psycopg.Error as exc:
            self.emit(WARN, "%s sequence kolona bağlanamadı (default yine çalışır): %s" % (
                seq["name"], pg_message(exc)))

    def _save(self, name, level, text, **data):
        data.update(table=name, state="failed" if data.get("error") else "done")
        self.result[name] = data
        self.emit(level, "%s: %s" % (name, text or "uygulanamadı: " + data["error"]), row=data)


class ObjectsJob(DefaultsJob):
    """View, materialized view, sequence ve fonksiyonlari hedefte olusturur."""

    def __init__(self, spec, store):
        super().__init__(spec, store)
        self.title = "Nesne Aktarımı"

    def _run(self):
        s = self.spec
        label = next(k["label"] for k in KINDS if k["key"] == s.kind)
        self.emit(STAGE, "Bağlantı ve karşılaştırma: %s" % label)
        self.emit(INFO, "Kaynak: %s · şema %s" % (s.source.label(), s.source_schema))
        self.emit(INFO, "Hedef : %s · şema %s" % (s.target.label(), s.target_schema))
        src = self._open(s.source, autocommit=True)
        dst = None
        try:
            dst = self._open(s.target, autocommit=True)
            if s.source_schema == s.target_schema and _same_database(src, dst):
                raise TransferError("Kaynak ve hedef aynı şema olamaz")
            found = {i["name"]: i for i in structure.compare_objects(
                src, dst, s.source_schema, s.target_schema, s.kind)}
            structure.set_target_path(dst, s.source_schema, s.target_schema)
            self.emit(PLAN, "%d nesne işlenecek" % len(s.tables))
            self.emit(STAGE, "Hedefte oluşturuluyor")
            waiting = []
            for name in s.tables:
                item = found.get(name)
                if item is None or item["status"] == "blocked":
                    self._save(name, ERROR, "", error=item["reason"] if item else "Kaynakta bulunamadı")
                elif item["status"] == "same":
                    self._save(name, INFO, "hedefte zaten var", same=1)
                else:
                    waiting.append(item)
            self._create_all(dst, waiting)
        finally:
            for conn in (src, dst):
                if conn is not None:
                    self._close(conn)
        rows = list(self.result.values())
        failed = sum(r["state"] == "failed" for r in rows)
        self.summary_text = "%s: %d oluşturuldu%s · %d zaten vardı%s" % (
            label, sum(r.get("added", 0) for r in rows),
            " · %d ilerletildi" % sum(r.get("replaced", 0) for r in rows) if s.kind == "sequence" else "",
            sum(r.get("same", 0) for r in rows), " · %d aktarılamadı" % failed if failed else "")
        self.status = "hata" if failed else "tamam"

    def _create_all(self, dst, waiting):
        """Nesneler birbirine bagli olabilir: ilerleme oldugu surece kalanlar yeniden denenir."""
        errors, total = {}, len(self.spec.tables)
        while waiting:
            left = []
            for item in waiting:
                self._check()
                name = item["name"]
                try:
                    with dst.transaction():
                        for statement in item["sql"]:
                            dst.execute(statement)
                except psycopg.Error as exc:
                    self._check()
                    errors[name] = create_message(exc)
                    left.append(item)
                    continue
                for note in item["notes"]:
                    self.emit(WARN, "%s: %s" % (name, note))
                if item["status"] == "replace":
                    self._save(name, OK, "last value %s → %s" % (item["target_value"], item["value"]), replaced=1)
                else:
                    self._save(name, OK, "oluşturuldu", added=1)
                self.emit(PROGRESS, "%d/%d nesne işlendi" % (len(self.result), total),
                          pct=min(99, int(len(self.result) * 100 / total)))
            if len(left) == len(waiting):
                break
            waiting = left
        for item in waiting:
            self._save(item["name"], ERROR, "", error=errors[item["name"]])


JOBS = {JOB_TYPE: TransferJob, DEFAULTS_TYPE: DefaultsJob, OBJECTS_TYPE: ObjectsJob}
