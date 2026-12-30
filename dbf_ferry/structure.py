"""Kaynaktaki nesnelerin tanimini katalogdan cikarip hedefte yeniden kurma.

Tanimlar search_path kaynak semaya ayarliyken okunur; o semadaki adlar boylece onsuz
yazilir. Hedefte search_path hedef sema iken calistirildiklarinda hedefin nesnelerine
baglanirlar. Hedefte var olan hicbir nesnenin uzerine yazilmaz.
"""

import re

from psycopg import sql

_KIND_WORD = {"f": "FUNCTION", "w": "FUNCTION", "p": "PROCEDURE"}


def set_path(conn, schema):
    conn.execute("SELECT set_config('search_path', quote_ident(%s), false)", (schema,))


def set_target_path(conn, source_schema, target_schema):
    """Kaynak sema public ise eklenti fonksiyonlari onsuz yazilir; onlar icin public de aranir."""
    set_path(conn, target_schema)
    if source_schema == "public" and target_schema != "public":
        conn.execute("SELECT set_config('search_path', quote_ident(%s) || ', public', false)",
                     (target_schema,))


def can_create(conn, schema):
    return conn.execute("SELECT has_schema_privilege(%s, 'CREATE')", (schema,)).fetchone()[0]


def _relation_names(conn, schema):
    return {r[0] for r in conn.execute("""
        SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s""", (schema,))}


def _mentions(text, source_schema, target_schema):
    """Metinde kaynak sema 'sema.' biciminde ya da search_path ayarinda geciyor mu?"""
    name = re.escape(source_schema)
    return source_schema != target_schema and re.search(
        r'(?<![\w"])"?%s"?\s*\.|search_path\s+TO\s[^\n]*\b%s\b' % (name, name), text) is not None


def missing_sequences(conn, defaults):
    """Default'larin kullandigi sequence'lerden baglantinin search_path'inde olmayanlar."""
    refs = sorted({s["ref"] for d in defaults for s in d["sequences"]})
    return {r[0] for r in conn.execute(
        "SELECT ref FROM unnest(%s::text[]) ref WHERE to_regclass(ref) IS NULL", (refs,))}


def sequence_options(seq):
    return sql.SQL("INCREMENT BY {} MINVALUE {} MAXVALUE {} START WITH {} CACHE {} {}").format(
        sql.Literal(seq["increment"]), sql.Literal(seq["min"]), sql.Literal(seq["max"]),
        sql.Literal(seq["start"]), sql.Literal(seq["cache"]),
        sql.SQL("CYCLE" if seq["cycle"] else "NO CYCLE"))


def create_sequence_sql(schema, seq):
    return sql.SQL("CREATE SEQUENCE {} AS {} {}").format(
        sql.Identifier(schema, seq["name"]), sql.SQL(seq["type"]), sequence_options(seq))


def create_enum_sql(schema, name, labels):
    return sql.SQL("CREATE TYPE {} AS ENUM ({})").format(
        sql.Identifier(schema, name), sql.SQL(", ").join(sql.Literal(x) for x in labels))


# ---------------------------------------------------------------- tablolar


def plan_tables(src, dst, src_schema, dst_schema, names, defaults):
    """Hedefte olmayan tablolar icin {ad: plan}. Plan ya 'error' ya da 'ddl' tasir."""
    if not names:
        return {}
    set_path(src, src_schema)
    set_target_path(dst, src_schema, dst_schema)
    plans = {n: {"columns": [], "binary": True, "notes": [], "error": "",
                 "ddl": {"types": [], "shared": [], "owned": [], "parts": [],
                         "unlogged": False, "after": [], "foreign": []}} for n in names}
    if not can_create(dst, dst_schema):
        for p in plans.values():
            p["error"] = "Hedefte bu tablo yok, şemada oluşturma (CREATE) yetkisi de yok"
        return plans
    taken = _relation_names(dst, dst_schema)

    for name, kind, persistence, rls, triggers in src.execute("""
        SELECT c.relname, c.relkind::text, c.relpersistence::text, c.relrowsecurity,
               EXISTS (SELECT 1 FROM pg_trigger t WHERE t.tgrelid = c.oid AND NOT t.tgisinternal)
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = ANY(%s)""", (src_schema, names)).fetchall():
        p = plans[name]
        p["ddl"]["unlogged"] = persistence == "u"
        if name in taken:
            p["error"] = "Hedefte aynı adda tablo olmayan bir nesne var"
        elif kind == "p":
            p["error"] = "Hedefte bu tablo yok; bölümlenmiş (partitioned) tablo otomatik oluşturulamaz"
        if triggers:
            p["notes"].append("Tetikleyiciler (trigger) taşınmaz")
        if rls:
            p["notes"].append("Satır güvenliği (RLS) kuralları taşınmaz")

    types = {}                                      # tip -> hedefte var mi
    enums = {}
    for r in src.execute("""
        SELECT t.oid::regtype::text, t.typname, array_agg(e.enumlabel::text ORDER BY e.enumsortorder)
        FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid
        JOIN pg_namespace n ON n.oid = t.typnamespace
        WHERE n.nspname = %s GROUP BY t.oid, t.typname""", (src_schema,)):
        enums[r[0]] = (r[1], r[2])

    for (name, col, type_, notnull, identity, generated, expr, collation, base, builtin, seq) in src.execute("""
        SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
               a.attidentity::text, a.attgenerated::text, pg_get_expr(d.adbin, d.adrelid),
               (SELECT quote_ident(cn.nspname) || '.' || quote_ident(co.collname)
                  FROM pg_collation co JOIN pg_namespace cn ON cn.oid = co.collnamespace
                 WHERE co.oid = a.attcollation AND a.attcollation <> t.typcollation),
               (CASE WHEN t.typcategory = 'A' AND t.typelem <> 0 THEN t.typelem ELSE t.oid END)::regtype::text,
               t.typnamespace = 'pg_catalog'::regnamespace AND t.typname !~ '^_?reg',
               (SELECT json_build_object('increment', q.seqincrement, 'min', q.seqmin, 'max', q.seqmax,
                         'start', q.seqstart, 'cache', q.seqcache, 'cycle', q.seqcycle)
                  FROM pg_depend p JOIN pg_sequence q ON q.seqrelid = p.objid
                 WHERE p.classid = 'pg_class'::regclass AND p.refclassid = 'pg_class'::regclass
                   AND p.refobjid = c.oid AND p.refobjsubid = a.attnum AND p.deptype = 'i')
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_type t ON t.oid = a.atttypid
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE n.nspname = %s AND c.relname = ANY(%s) AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY c.oid, a.attnum""", (src_schema, names)).fetchall():
        p = plans[name]
        if base not in types:
            types[base] = dst.execute("SELECT to_regtype(%s) IS NOT NULL", (base,)).fetchone()[0]
        if not types[base]:
            if base in enums:
                if enums[base] not in p["ddl"]["types"]:
                    p["ddl"]["types"].append(enums[base])
            elif not p["error"]:
                p["error"] = "Hedefte tip yok: %s (%s sütunu)" % (base, col)
        part = [sql.Identifier(col), sql.SQL(type_)]
        if collation:
            part.append(sql.SQL("COLLATE " + collation))
        if generated:
            part.append(sql.SQL("GENERATED ALWAYS AS (" + expr + ") "
                                + ("STORED" if generated == "s" else "VIRTUAL")))
        else:
            p["columns"].append(col)
            p["binary"] = p["binary"] and builtin
            if identity:
                part.append(sql.SQL("GENERATED %s AS IDENTITY" % (
                    "ALWAYS" if identity == "a" else "BY DEFAULT")))
                if seq:
                    part.append(sql.SQL("(") + sequence_options(seq) + sql.SQL(")"))
            elif expr is not None:
                part.append(sql.SQL("DEFAULT " + expr))
        if notnull:
            part.append(sql.SQL("NOT NULL"))
        p["ddl"]["parts"].append(sql.SQL(" ").join(part))

    absent = missing_sequences(dst, defaults)
    for item in defaults:                           # default'larin kullandigi sequence'ler
        p = plans.get(item["table"])
        for seq in item["sequences"] if p else ():
            if seq["ref"] not in absent:
                continue
            if not seq["local"]:
                p["error"] = p["error"] or "Hedefte sequence yok (başka şemada): %s" % seq["ref"]
            elif seq["owned"]:
                p["ddl"]["owned"].append((seq, item["column"]))
            else:
                p["ddl"]["shared"].append(seq)

    for name, con, kind, definition, parent in src.execute("""
        SELECT c.relname, k.conname, k.contype::text, pg_get_constraintdef(k.oid),
               CASE WHEN k.confrelid <> 0 THEN k.confrelid::regclass::text END
        FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = ANY(%s) AND k.contype IN ('p','u','x','c','f')
        ORDER BY array_position(ARRAY['p','u','x','c','f'], k.contype::text), k.conname""",
            (src_schema, names)).fetchall():
        statement = sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} ").format(
            sql.Identifier(dst_schema, name), sql.Identifier(con)) + sql.SQL(definition)
        if kind == "f":
            plans[name]["ddl"]["foreign"].append((con, parent, statement))
        else:
            plans[name]["ddl"]["after"].append(statement)

    for name, definition in _indexes(src, src_schema, names):
        plans[name]["ddl"]["after"].append(sql.SQL(definition))
    for p in plans.values():
        if not p["columns"] and not p["error"]:
            p["error"] = "Aktarılacak sütun yok"
    return plans


def _indexes(conn, schema, names):
    """Kisitlardan (PK, unique...) bagimsiz index'ler; tablo adi search_path'e gore onsuzdur."""
    return conn.execute("""
        SELECT c.relname, pg_get_indexdef(i.indexrelid, 0, true)
        FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = ANY(%s) AND i.indisvalid
          AND NOT EXISTS (SELECT 1 FROM pg_constraint k
                          WHERE k.conindid = i.indexrelid AND k.contype IN ('p','u','x'))
        ORDER BY i.indexrelid""", (schema, list(names))).fetchall()


def create_table(dst, schema, name, ddl):
    for seq, _ in ddl["owned"]:
        dst.execute(create_sequence_sql(schema, seq))
    dst.execute(sql.SQL("CREATE {}TABLE {} ({})").format(
        sql.SQL("UNLOGGED " if ddl["unlogged"] else ""), sql.Identifier(schema, name),
        sql.SQL(", ").join(ddl["parts"])))
    for seq, col in ddl["owned"]:
        dst.execute(sql.SQL("ALTER SEQUENCE {} OWNED BY {}").format(
            sql.Identifier(schema, seq["name"]), sql.Identifier(schema, name, col)))


# --------------------------------------------- view, sequence ve fonksiyonlar


def _views(conn, schema, relkind):
    set_path(conn, schema)
    return {r[0]: {"definition": r[1].strip().rstrip(";"), "options": r[2], "populated": r[3],
                   "extension": r[4]} for r in conn.execute("""
        SELECT c.relname, pg_get_viewdef(c.oid), coalesce(array_to_string(c.reloptions, ', '), ''),
               c.relispopulated,
               EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                         AND d.objid = c.oid AND d.deptype = 'e')
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relkind::text = %s ORDER BY 1""", (schema, relkind))}


def _functions(conn, schema):
    set_path(conn, schema)
    out = {}
    for r in conn.execute("""
        SELECT p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')', p.prokind::text,
               l.lanname, p.prosecdef, quote_ident(n.nspname) || '.' || quote_ident(p.proname),
               quote_ident(p.proname),
               CASE WHEN p.prokind <> 'a' THEN pg_get_functiondef(p.oid) END,
               EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass
                         AND d.objid = p.oid AND d.deptype = 'e')
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        JOIN pg_language l ON l.oid = p.prolang
        WHERE n.nspname = %s ORDER BY 1""", (schema,)):
        body = None
        if r[6] is not None:
            head = "CREATE OR REPLACE %s %s" % (_KIND_WORD[r[1]], r[4])
            if r[6].startswith(head + "("):
                body = r[6][len(head):]
        out[r[0]] = {"kind": r[1], "language": r[2], "definer": r[3], "ident": r[5],
                     "definition": body, "extension": r[7]}
    return out


def _sequences(conn, schema):
    """Identity kolonlarin ic sequence'leri haric; onlar tablonun parcasidir."""
    return {r[0]: r[1] for r in conn.execute("""
        SELECT c.relname, json_build_object('name', c.relname,
                 'type', format_type(q.seqtypid, NULL), 'increment', q.seqincrement,
                 'min', q.seqmin, 'max', q.seqmax, 'start', q.seqstart, 'cache', q.seqcache,
                 'cycle', q.seqcycle, 'last', s.last_value,
                 'readable', has_sequence_privilege(c.oid, 'SELECT, USAGE'),
                 'writable', has_sequence_privilege(c.oid, 'UPDATE'))
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_sequence q ON q.seqrelid = c.oid
        JOIN pg_sequences s ON s.schemaname = n.nspname AND s.sequencename = c.relname
        WHERE n.nspname = %s AND NOT EXISTS (
              SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                 AND d.objid = c.oid AND d.deptype = 'i')
        ORDER BY 1""", (schema,))}


def list_named(conn, schema, kind):
    if kind == "sequence":
        return [{"name": n, "value": s["last"]} for n, s in _sequences(conn, schema).items()]
    found = _functions(conn, schema) if kind == "function" else _views(
        conn, schema, "v" if kind == "view" else "m")
    return [{"name": n, "value": "Var"} for n in found]


def compare_objects(src, dst, src_schema, dst_schema, kind):
    """Her nesne icin durum ve (olusturulacaksa) calistirilacak 'sql' listesi."""
    creatable = can_create(dst, dst_schema)
    if kind == "sequence":
        items = _compare_sequences(src, dst, src_schema, dst_schema)
    elif kind == "function":
        items = _compare_functions(src, dst, src_schema, dst_schema)
    else:
        items = _compare_views(src, dst, src_schema, dst_schema, kind)
    for item in items:
        if item["status"] == "ready" and not creatable:
            item.update(status="blocked", reason="Hedef şemada oluşturma (CREATE) yetkisi yok")
    return items


def _item(name, value, target_value):
    return {"name": name, "value": value, "target_value": target_value,
            "status": "ready", "reason": "", "notes": [], "sql": []}


def _block(item, reason):
    item["status"], item["reason"] = "blocked", reason


def _compare_views(src, dst, src_schema, dst_schema, kind):
    relkind, word = ("v", "VIEW") if kind == "view" else ("m", "MATERIALIZED VIEW")
    source, target = _views(src, src_schema, relkind), _views(dst, dst_schema, relkind)
    taken = _relation_names(dst, dst_schema)
    indexes = {}
    if relkind == "m":
        for name, definition in _indexes(src, src_schema, source):
            indexes.setdefault(name, []).append(sql.SQL(definition))
    items = []
    for name, v in source.items():
        t = target.get(name)
        item = _item(name, "Var", "Var" if t else None)
        items.append(item)
        if v["extension"]:
            _block(item, "Eklentiye (extension) ait; hedefte eklenti kurulmalı")
        elif t and (t["definition"], t["options"]) == (v["definition"], v["options"]):
            item["status"] = "same"
        elif t:
            _block(item, "Hedefte farklı bir tanımı var, üzerine yazılmaz")
        elif name in taken:
            _block(item, "Hedefte aynı adda başka bir nesne var")
        else:
            if _mentions(v["definition"], src_schema, dst_schema):
                item["notes"].append("Tanımda kaynak şema adı geçiyor, kontrol edin")
            item["sql"] = [sql.SQL("CREATE {} {}{} AS {}{}").format(
                sql.SQL(word), sql.Identifier(dst_schema, name),
                sql.SQL(" WITH (%s)" % v["options"] if v["options"] else ""),
                sql.SQL(v["definition"]),
                sql.SQL(" WITH NO DATA" if relkind == "m" and not v["populated"] else ""))]
            item["sql"] += indexes.get(name, [])
    return items


def _compare_functions(src, dst, src_schema, dst_schema):
    source, target = _functions(src, src_schema), _functions(dst, dst_schema)
    items = []
    for name, f in source.items():
        t = target.get(name)
        item = _item(name, "Var", "Var" if t else None)
        items.append(item)
        if f["extension"]:
            _block(item, "Eklentiye (extension) ait; hedefte eklenti kurulmalı")
        elif f["definition"] is None:
            _block(item, "Aggregate fonksiyonlar taşınamaz")
        elif t and t["definition"] == f["definition"]:
            item["status"] = "same"
        elif t:
            _block(item, "Hedefte farklı bir tanımı var, üzerine yazılmaz")
        elif f["language"] in ("c", "internal"):
            _block(item, "%s dilinde; yalnızca veritabanı yöneticisi oluşturabilir" % f["language"])
        else:
            if _mentions(f["definition"], src_schema, dst_schema):
                item["notes"].append("Tanımda kaynak şema adı (%s) geçiyor, kontrol edin" % src_schema)
            if f["definer"]:
                item["notes"].append("SECURITY DEFINER: hedef kullanıcının yetkisiyle çalışacak")
            item["sql"] = [sql.SQL("CREATE {} {}.").format(
                sql.SQL(_KIND_WORD[f["kind"]]), sql.Identifier(dst_schema))
                + sql.SQL(f["ident"] + f["definition"])]
    return items


def _compare_sequences(src, dst, src_schema, dst_schema):
    source, target = _sequences(src, src_schema), _sequences(dst, dst_schema)
    taken = _relation_names(dst, dst_schema)
    items = []
    for name, s in source.items():
        t = target.get(name)
        item = _item(name, s["last"], t["last"] if t else None)
        items.append(item)
        setval = [sql.SQL("SELECT setval({}::regclass, {})").format(
            sql.Literal(sql.Identifier(dst_schema, name).as_string(dst)),
            sql.Literal(s["last"]))] if s["last"] is not None else []
        if not s["readable"]:
            _block(item, "Kaynakta sequence okuma yetkisi yok, last value bilinmiyor")
        elif t is None and name in taken:
            _block(item, "Hedefte aynı adda başka bir nesne var")
        elif t is None:
            item["sql"] = [create_sequence_sql(dst_schema, s)] + setval
        elif not t["readable"]:
            _block(item, "Hedefte sequence okuma yetkisi yok")
        elif s["last"] is None or s["increment"] < 0 or (t["last"] is not None and t["last"] >= s["last"]):
            item["status"] = "same"
        elif not t["writable"]:
            _block(item, "Hedefte sequence ilerletme (UPDATE) yetkisi yok")
        else:
            item["status"], item["sql"] = "replace", setval
    return items
