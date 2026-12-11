import sqlite3
import os
import json
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, 'reavaliacao.db')


def utc_para_local(valor):
    """Converte um horário gravado no banco (ISO, em UTC — datetime.utcnow()) para o
    horário local do servidor (Brasília). Retorna datetime sem fuso, ou None."""
    if not valor:
        return None
    try:
        dt = datetime.fromisoformat(str(valor))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().replace(tzinfo=None)


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            name     TEXT UNIQUE NOT NULL,
            role     TEXT NOT NULL DEFAULT 'servidor',
            password TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS assets (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            planilha         TEXT NOT NULL,
            row_index        INTEGER NOT NULL,
            natureza_despesa TEXT,
            material         TEXT,
            nrp              TEXT,
            tipo             TEXT,
            marca            TEXT,
            modelo           TEXT,
            data_tombamento  TEXT,
            valor_contabil   REAL,
            valor_atual      REAL
        );

        CREATE TABLE IF NOT EXISTS assignments (
            asset_id    INTEGER PRIMARY KEY REFERENCES assets(id),
            user_id     INTEGER NOT NULL REFERENCES users(id),
            assigned_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS reviews (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            asset_id        INTEGER UNIQUE REFERENCES assets(id),
            valor_mercado   REAL NOT NULL,
            screenshot_path TEXT,
            user_id         INTEGER REFERENCES users(id),
            updated_at      TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_log (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            action         TEXT NOT NULL,
            asset_id       INTEGER,
            admin_id       INTEGER NOT NULL,
            target_user_id INTEGER,
            justificativa  TEXT,
            created_at     TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_assets_group
            ON assets (planilha, tipo, material, marca, modelo);

        -- Bens incluídos em um pacote offline baixado pelo servidor ("em avaliação
        -- offline"). A distribuição preserva esses bens com o servidor até que sejam
        -- avaliados ou que o admin libere a marcação.
        CREATE TABLE IF NOT EXISTS offline_checkouts (
            asset_id    INTEGER PRIMARY KEY REFERENCES assets(id),
            user_id     INTEGER NOT NULL REFERENCES users(id),
            created_at  TEXT NOT NULL
        );
    """)
    conn.commit()
    # Migração: adiciona colunas novas se ainda não existirem
    for col, defn in [
        ('prices',          'TEXT'),
        ('screenshot_paths','TEXT'),
        ('observacao',      'TEXT'),
        ('metodologia',     'TEXT DEFAULT "M1"'),
        ('ipca_percentual', 'REAL'),
        ('referencia_preco','TEXT'),
        ('origem',          'TEXT'),
        ('acervo_ref',      'TEXT'),   # M2: JSON com os bens do acervo (SIGMAS) usados
    ]:
        try:
            conn.execute(f'ALTER TABLE reviews ADD COLUMN {col} {defn}')
            conn.commit()
        except Exception:
            pass
    # Referência do valor pesquisado: converte as chaves antigas para as atuais
    for antiga, nova in (('usado_igual', 'usado_identico'),
                         ('novo_igual', 'novo_equivalente'),
                         ('novo_similar', 'novo_equivalente')):
        conn.execute('UPDATE reviews SET referencia_preco = ? WHERE referencia_preco = ?',
                     (nova, antiga))
    conn.commit()
    # fonte do bem: NULL = planilha Excel; 'sigmas' = importado da API do SIGMAS
    try:
        conn.execute('ALTER TABLE assets ADD COLUMN fonte TEXT')
        conn.commit()
    except Exception:
        pass
    conn.close()


def _row_to_dict(row):
    return dict(row) if row else None


# ── Users ──────────────────────────────────────────────────────────────────

def create_user(name, password_hash, role='servidor'):
    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO users (name, role, password) VALUES (?, ?, ?)",
            (name, role, password_hash)
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def update_user_password(user_id, password_hash):
    conn = get_db()
    conn.execute("UPDATE users SET password = ? WHERE id = ?", (password_hash, user_id))
    conn.commit()
    conn.close()


def get_user_by_name(name):
    conn = get_db()
    row = conn.execute("SELECT * FROM users WHERE name = ?", (name,)).fetchone()
    conn.close()
    return _row_to_dict(row)


def get_user_by_id(user_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    conn.close()
    return _row_to_dict(row)


def get_all_users():
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM users WHERE role = 'servidor' ORDER BY name"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Assets ─────────────────────────────────────────────────────────────────

def count_assets():
    conn = get_db()
    n = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    conn.close()
    return n


def get_asset(asset_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    conn.close()
    return _row_to_dict(row)


def get_planilha_table(planilha, status='todos', busca='', limit=200, offset=0):
    """Linhas de uma planilha com a avaliação (se houver), para a tela do admin.
    status: 'todos' | 'avaliados' | 'pendentes'. Retorna (linhas, resumo), em que o
    resumo considera os filtros: total, avaliados, soma do valor contábil e
    `avaliados_vbr` (dados dos bens avaliados para a soma do VBR, feita na rota)."""
    where = ['a.planilha = ?']
    params = [planilha]
    if status == 'avaliados':
        where.append('r.asset_id IS NOT NULL')
    elif status == 'pendentes':
        where.append('r.asset_id IS NULL')
    busca = (busca or '').strip()
    if busca:
        like = f'%{busca}%'
        where.append('(a.nrp LIKE ? OR a.material LIKE ? OR a.marca LIKE ? OR a.modelo LIKE ?)')
        params += [like] * 4
    where_sql = ' AND '.join(where)
    conn = get_db()
    resumo = conn.execute(f"""
        SELECT COUNT(*) AS total,
               COUNT(r.asset_id) AS avaliados,
               COALESCE(SUM(a.valor_contabil), 0) AS soma_contabil
        FROM assets a LEFT JOIN reviews r ON r.asset_id = a.id
        WHERE {where_sql}
    """, params).fetchone()
    # O VBR depende do FR (calculado em Python), então a soma usa todos os avaliados
    # do filtro, não só os da página
    avaliados_vbr = [dict(x) for x in conn.execute(f"""
        SELECT a.natureza_despesa, a.data_tombamento, r.valor_mercado, r.referencia_preco
        FROM assets a JOIN reviews r ON r.asset_id = a.id
        WHERE {where_sql}
    """, params).fetchall()]
    rows = conn.execute(f"""
        SELECT a.id, a.row_index, a.natureza_despesa, a.nrp, a.tipo, a.material, a.marca, a.modelo,
               a.data_tombamento, a.valor_contabil, a.valor_atual, a.fonte,
               r.valor_mercado, r.metodologia, r.referencia_preco, r.ipca_percentual,
               r.observacao, r.screenshot_paths, r.screenshot_path, r.origem, r.updated_at,
               ur.name AS avaliador, ua.name AS responsavel
        FROM assets a
        LEFT JOIN reviews r      ON r.asset_id = a.id
        LEFT JOIN users ur       ON ur.id = r.user_id
        LEFT JOIN assignments asg ON asg.asset_id = a.id
        LEFT JOIN users ua       ON ua.id = asg.user_id
        WHERE {where_sql}
        ORDER BY COALESCE(a.fonte, '') , a.row_index
        LIMIT ? OFFSET ?
    """, params + [limit, offset]).fetchall()
    conn.close()
    linhas = []
    for row in rows:
        d = dict(row)
        if d['screenshot_paths']:
            d['prints'] = json.loads(d['screenshot_paths'])
        else:
            d['prints'] = [d['screenshot_path']] if d['screenshot_path'] else []
        linhas.append(d)
    resumo = dict(resumo)
    resumo['avaliados_vbr'] = avaliados_vbr
    return linhas, resumo


def get_asset_count_by_nd():
    """{nd (só dígitos): quantidade de bens cadastrados}."""
    conn = get_db()
    rows = conn.execute(
        "SELECT natureza_despesa, COUNT(*) FROM assets GROUP BY natureza_despesa"
    ).fetchall()
    conn.close()
    contagem = {}
    for nd, qtd in rows:
        chave = ''.join(ch for ch in str(nd or '') if ch.isdigit())
        if chave:
            contagem[chave] = contagem.get(chave, 0) + qtd
    return contagem


def get_distinct_planilhas():
    conn = get_db()
    rows = conn.execute(
        "SELECT DISTINCT planilha FROM assets ORDER BY planilha"
    ).fetchall()
    conn.close()
    return [r[0] for r in rows]


def get_unassigned_count_by_planilha():
    conn = get_db()
    rows = conn.execute("""
        SELECT a.planilha, COUNT(*) as total
        FROM assets a
        LEFT JOIN assignments asg ON a.id = asg.asset_id
        WHERE asg.asset_id IS NULL
        GROUP BY a.planilha
        ORDER BY a.planilha
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_unassigned_total():
    conn = get_db()
    n = conn.execute("""
        SELECT COUNT(*) FROM assets a
        LEFT JOIN assignments asg ON a.id = asg.asset_id
        WHERE asg.asset_id IS NULL
    """).fetchone()[0]
    conn.close()
    return n


# ── Assignments ────────────────────────────────────────────────────────────

def assign_by_planilha(planilha, user_id):
    now = datetime.utcnow().isoformat()
    conn = get_db()
    conn.execute("""
        INSERT OR IGNORE INTO assignments (asset_id, user_id, assigned_at)
        SELECT a.id, ?, ?
        FROM assets a
        LEFT JOIN assignments asg ON a.id = asg.asset_id
        WHERE a.planilha = ? AND asg.asset_id IS NULL
    """, (user_id, now, planilha))
    count = conn.execute("SELECT changes()").fetchone()[0]
    conn.commit()
    conn.close()
    return count


def assign_by_quantity(n, user_id):
    now = datetime.utcnow().isoformat()
    conn = get_db()
    rows = conn.execute("""
        SELECT a.id FROM assets a
        LEFT JOIN assignments asg ON a.id = asg.asset_id
        WHERE asg.asset_id IS NULL
        ORDER BY a.planilha, a.row_index
        LIMIT ?
    """, (n,)).fetchall()
    ids = [r[0] for r in rows]
    if ids:
        conn.executemany(
            "INSERT OR IGNORE INTO assignments (asset_id, user_id, assigned_at) VALUES (?, ?, ?)",
            [(aid, user_id, now) for aid in ids]
        )
        conn.commit()
    conn.close()
    return len(ids)


def assign_by_unique_groups(planilha, n_groups, user_id):
    """
    Atribui N grupos únicos (tipo+material+marca+modelo) de uma planilha ao servidor.
    Só seleciona grupos onde nenhum ativo ainda foi atribuído.
    Retorna (total_assets_assigned, groups_assigned).
    """
    now = datetime.utcnow().isoformat()
    conn = get_db()

    # Grupos completos (material+marca+modelo preenchidos) ainda não atribuídos
    complete_groups = conn.execute("""
        SELECT COALESCE(tipo,'') AS t, material, marca, modelo
        FROM assets
        WHERE planilha = ?
          AND material IS NOT NULL AND marca IS NOT NULL AND modelo IS NOT NULL
        GROUP BY COALESCE(tipo,''), material, marca, modelo
        HAVING SUM(CASE WHEN id IN (SELECT asset_id FROM assignments) THEN 1 ELSE 0 END) = 0
        ORDER BY MIN(row_index)
        LIMIT ?
    """, (planilha, n_groups)).fetchall()

    assets_assigned = 0
    groups_assigned = 0

    for g in complete_groups:
        conn.execute("""
            INSERT OR IGNORE INTO assignments (asset_id, user_id, assigned_at)
            SELECT id, ?, ? FROM assets
            WHERE planilha = ?
              AND COALESCE(tipo,'') = ? AND material = ? AND marca = ? AND modelo = ?
        """, (user_id, now, planilha, g['t'], g['material'], g['marca'], g['modelo']))
        n = conn.execute("SELECT changes()").fetchone()[0]
        assets_assigned += n
        groups_assigned += 1

    # Ativos individuais (sem material/marca/modelo completo) — cada um é seu próprio grupo
    remaining = n_groups - groups_assigned
    if remaining > 0:
        individuals = conn.execute("""
            SELECT id FROM assets
            WHERE planilha = ?
              AND (material IS NULL OR marca IS NULL OR modelo IS NULL)
              AND id NOT IN (SELECT asset_id FROM assignments)
            ORDER BY row_index
            LIMIT ?
        """, (planilha, remaining)).fetchall()
        for a in individuals:
            conn.execute(
                "INSERT OR IGNORE INTO assignments (asset_id, user_id, assigned_at) VALUES (?,?,?)",
                (a['id'], user_id, now)
            )
            assets_assigned += 1
            groups_assigned += 1

    conn.commit()
    conn.close()
    return assets_assigned, groups_assigned


def clear_pending_assignments():
    """Remove atribuições de bens ainda não avaliados (preserva as de bens já avaliados
    e as de bens em avaliação offline)."""
    conn = get_db()
    conn.execute("""
        DELETE FROM assignments
        WHERE asset_id NOT IN (SELECT asset_id FROM reviews)
          AND asset_id NOT IN (SELECT asset_id FROM offline_checkouts)
    """)
    count = conn.execute("SELECT changes()").fetchone()[0]
    conn.commit()
    conn.close()
    return count


def assign_balanced_spread(user_ids):
    """
    Redistribui todos os bens pendentes (sem review) entre os servidores em user_ids,
    balanceando por número de grupos (tipo+material+marca+modelo) — a unidade real de
    esforço, já que avaliar 1 bem do grupo propaga para os demais do mesmo grupo.
    Processa os grupos em ordem decrescente de tamanho, atribuindo cada um ao servidor
    com menos grupos no momento, o que espalha os grupos gigantes entre servidores
    diferentes antes de nivelar o restante entre todos.
    Retorna {user_id: {"groups": n, "assets": n}}.
    """
    now = datetime.utcnow().isoformat()
    conn = get_db()

    complete_groups = conn.execute("""
        SELECT planilha, COALESCE(tipo,'') AS t, material, marca, modelo, COUNT(*) AS n
        FROM assets
        WHERE material IS NOT NULL AND marca IS NOT NULL AND modelo IS NOT NULL
          AND id NOT IN (SELECT asset_id FROM reviews)
          AND id NOT IN (SELECT asset_id FROM offline_checkouts)
        GROUP BY planilha, COALESCE(tipo,''), material, marca, modelo
        ORDER BY n DESC
    """).fetchall()

    individuals = conn.execute("""
        SELECT id FROM assets
        WHERE (material IS NULL OR marca IS NULL OR modelo IS NULL)
          AND id NOT IN (SELECT asset_id FROM reviews)
          AND id NOT IN (SELECT asset_id FROM offline_checkouts)
    """).fetchall()

    load = {uid: {"groups": 0, "assets": 0} for uid in user_ids}

    def least_loaded():
        return min(user_ids, key=lambda u: (load[u]["groups"], load[u]["assets"]))

    inserts = []
    for g in complete_groups:
        uid = least_loaded()
        rows = conn.execute("""
            SELECT id FROM assets
            WHERE planilha = ? AND COALESCE(tipo,'') = ? AND material = ? AND marca = ? AND modelo = ?
              AND id NOT IN (SELECT asset_id FROM reviews)
              AND id NOT IN (SELECT asset_id FROM offline_checkouts)
        """, (g['planilha'], g['t'], g['material'], g['marca'], g['modelo'])).fetchall()
        for a in rows:
            inserts.append((a['id'], uid, now))
        load[uid]["groups"] += 1
        load[uid]["assets"] += len(rows)

    for a in individuals:
        uid = least_loaded()
        inserts.append((a['id'], uid, now))
        load[uid]["groups"] += 1
        load[uid]["assets"] += 1

    conn.executemany(
        "INSERT OR IGNORE INTO assignments (asset_id, user_id, assigned_at) VALUES (?,?,?)",
        inserts
    )
    conn.commit()
    conn.close()
    return load


def reassign_pending(from_user_id, to_user_id):
    """Move bens não avaliados de um servidor para outro (exceto os em avaliação offline,
    que só se movem depois que o admin libera a marcação)."""
    now = datetime.utcnow().isoformat()
    conn = get_db()
    conn.execute("""
        UPDATE assignments SET user_id = ?, assigned_at = ?
        WHERE user_id = ?
          AND asset_id NOT IN (SELECT asset_id FROM reviews)
          AND asset_id NOT IN (SELECT asset_id FROM offline_checkouts)
    """, (to_user_id, now, from_user_id))
    count = conn.execute("SELECT changes()").fetchone()[0]
    conn.commit()
    conn.close()
    return count


def get_assets_for_user(user_id):
    conn = get_db()
    rows = conn.execute("""
        SELECT a.*, r.valor_mercado, r.screenshot_path, r.observacao,
               r.metodologia, r.ipca_percentual, r.referencia_preco, r.origem,
               r.updated_at AS reviewed_at
        FROM assets a
        JOIN assignments asg ON a.id = asg.asset_id
        LEFT JOIN reviews r ON a.id = r.asset_id
        WHERE asg.user_id = ?
        ORDER BY a.planilha, a.row_index
    """, (user_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_next_pending_asset(user_id):
    conn = get_db()
    row = conn.execute("""
        SELECT a.*
        FROM assets a
        JOIN assignments asg ON a.id = asg.asset_id
        LEFT JOIN reviews r ON a.id = r.asset_id
        WHERE asg.user_id = ? AND r.id IS NULL
        ORDER BY a.planilha, a.row_index
        LIMIT 1
    """, (user_id,)).fetchone()
    conn.close()
    return _row_to_dict(row)


def get_adjacent_asset_ids(user_id, current_asset_id):
    """Retorna (prev_id, next_id, posição_1based, total) para o asset atual."""
    conn = get_db()
    rows = conn.execute("""
        SELECT a.id
        FROM assets a
        JOIN assignments asg ON a.id = asg.asset_id
        WHERE asg.user_id = ?
        ORDER BY a.planilha, a.row_index
    """, (user_id,)).fetchall()
    conn.close()
    ids = [r[0] for r in rows]
    if current_asset_id not in ids:
        return None, None, None, len(ids)
    idx = ids.index(current_asset_id)
    prev_id = ids[idx - 1] if idx > 0 else None
    next_id = ids[idx + 1] if idx < len(ids) - 1 else None
    return prev_id, next_id, idx + 1, len(ids)


# ── Reviews ────────────────────────────────────────────────────────────────

def save_review(asset_id, user_id, valor_mercado, screenshot_path=None,
                prices=None, screenshot_paths=None, observacao=None,
                metodologia='M1', ipca_percentual=None, referencia_preco=None,
                origem=None, atualizar_grupo=False, acervo_ref=None):
    """Grava a avaliação e propaga para os idênticos ainda sem avaliação.
    atualizar_grupo=True (ajuste de avaliação já feita): também sobrescreve as
    avaliações dos idênticos atribuídos ao mesmo servidor. Retorna quantas
    avaliações de outros bens foram sobrescritas."""
    now = datetime.utcnow().isoformat()
    atualizados = 0
    prices_json = json.dumps(prices) if prices else None
    paths_json  = json.dumps(screenshot_paths) if screenshot_paths else None
    acervo_json = json.dumps(acervo_ref, ensure_ascii=False) if acervo_ref else None
    conn = get_db()
    conn.execute("""
        INSERT INTO reviews
            (asset_id, user_id, valor_mercado, screenshot_path, prices, screenshot_paths,
             observacao, metodologia, ipca_percentual, referencia_preco, origem, updated_at,
             acervo_ref)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(asset_id) DO UPDATE SET
            valor_mercado    = excluded.valor_mercado,
            screenshot_path  = excluded.screenshot_path,
            prices           = excluded.prices,
            screenshot_paths = excluded.screenshot_paths,
            observacao       = excluded.observacao,
            metodologia      = excluded.metodologia,
            ipca_percentual  = excluded.ipca_percentual,
            referencia_preco = excluded.referencia_preco,
            origem           = excluded.origem,
            user_id          = excluded.user_id,
            updated_at       = excluded.updated_at,
            acervo_ref       = excluded.acervo_ref
    """, (asset_id, user_id, valor_mercado, screenshot_path, prices_json, paths_json,
          observacao, metodologia, ipca_percentual, referencia_preco, origem, now,
          acervo_json))

    fields = conn.execute(
        "SELECT material, marca, modelo, tipo FROM assets WHERE id = ?", (asset_id,)
    ).fetchone()
    if fields and fields['material'] and fields['marca'] and fields['modelo']:
        conn.execute("""
            INSERT OR IGNORE INTO reviews
                (asset_id, user_id, valor_mercado, screenshot_path, prices, screenshot_paths,
                 observacao, metodologia, ipca_percentual, referencia_preco, origem, updated_at,
                 acervo_ref)
            SELECT a.id, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            FROM assets a
            WHERE a.material = ? AND a.marca = ? AND a.modelo = ?
              AND COALESCE(a.tipo, '') = COALESCE(?, '')
              AND a.id != ?
        """, (user_id, valor_mercado, screenshot_path, prices_json, paths_json, observacao,
              metodologia, ipca_percentual, referencia_preco, origem, now, acervo_json,
              fields['material'], fields['marca'], fields['modelo'], fields['tipo'], asset_id))

        if atualizar_grupo:
            atualizados = conn.execute("""
                UPDATE reviews SET
                    valor_mercado = ?, screenshot_path = ?, prices = ?, screenshot_paths = ?,
                    observacao = ?, metodologia = ?, ipca_percentual = ?, referencia_preco = ?,
                    origem = ?, user_id = ?, updated_at = ?, acervo_ref = ?
                WHERE asset_id IN (
                    SELECT a.id FROM assets a
                    JOIN assignments asg ON a.id = asg.asset_id
                    WHERE a.material = ? AND a.marca = ? AND a.modelo = ?
                      AND COALESCE(a.tipo, '') = COALESCE(?, '')
                      AND asg.user_id = ? AND a.id != ?
                )
                  AND updated_at != ?
            """, (valor_mercado, screenshot_path, prices_json, paths_json, observacao,
                  metodologia, ipca_percentual, referencia_preco, origem, user_id, now,
                  acervo_json, fields['material'], fields['marca'], fields['modelo'], fields['tipo'],
                  user_id, asset_id, now)).rowcount

    # Bens avaliados deixam de estar "em avaliação offline"
    conn.execute(
        "DELETE FROM offline_checkouts WHERE asset_id IN (SELECT asset_id FROM reviews)"
    )
    conn.commit()
    conn.close()
    return atualizados


def get_group_size(asset_id):
    conn = get_db()
    fields = conn.execute(
        "SELECT material, marca, modelo, tipo FROM assets WHERE id = ?", (asset_id,)
    ).fetchone()
    if not fields or not fields['material'] or not fields['marca'] or not fields['modelo']:
        conn.close()
        return 1
    row = conn.execute("""
        SELECT COUNT(*) as cnt FROM assets
        WHERE material = ? AND marca = ? AND modelo = ?
          AND COALESCE(tipo, '') = COALESCE(?, '')
    """, (fields['material'], fields['marca'], fields['modelo'], fields['tipo'])).fetchone()
    conn.close()
    return row['cnt'] if row else 1


def get_review(asset_id):
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM reviews WHERE asset_id = ?", (asset_id,)
    ).fetchone()
    conn.close()
    d = _row_to_dict(row)
    if not d:
        return d
    d['prices'] = json.loads(d['prices']) if d.get('prices') else []
    d['acervo_ref'] = json.loads(d['acervo_ref']) if d.get('acervo_ref') else []
    raw_paths = d.get('screenshot_paths')
    if raw_paths:
        d['screenshot_paths'] = json.loads(raw_paths)
    elif d.get('screenshot_path'):
        d['screenshot_paths'] = [d['screenshot_path']]
    else:
        d['screenshot_paths'] = []
    return d


def get_group_reviewed_count(asset_id, user_id):
    """Retorna quantas avaliações existem no mesmo grupo atribuídas ao servidor."""
    conn = get_db()
    fields = conn.execute(
        "SELECT material, marca, modelo, tipo FROM assets WHERE id = ?", (asset_id,)
    ).fetchone()
    if not fields or not fields['material'] or not fields['marca'] or not fields['modelo']:
        conn.close()
        return 1
    row = conn.execute("""
        SELECT COUNT(*) as cnt FROM reviews r
        JOIN assets a ON r.asset_id = a.id
        JOIN assignments asg ON a.id = asg.asset_id
        WHERE a.material = ? AND a.marca = ? AND a.modelo = ?
          AND COALESCE(a.tipo, '') = COALESCE(?, '')
          AND asg.user_id = ?
    """, (fields['material'], fields['marca'], fields['modelo'], fields['tipo'], user_id)).fetchone()
    conn.close()
    return row['cnt'] if row else 1


def delete_review(asset_id, user_id):
    """Remove a avaliação deste bem e de todos os do mesmo grupo (mesmo tipo) atribuídos ao mesmo servidor."""
    conn = get_db()
    fields = conn.execute(
        "SELECT material, marca, modelo, tipo FROM assets WHERE id = ?", (asset_id,)
    ).fetchone()
    if fields and fields['material'] and fields['marca'] and fields['modelo']:
        conn.execute("""
            DELETE FROM reviews
            WHERE asset_id IN (
                SELECT a.id FROM assets a
                JOIN assignments asg ON a.id = asg.asset_id
                WHERE a.material = ? AND a.marca = ? AND a.modelo = ?
                  AND COALESCE(a.tipo, '') = COALESCE(?, '')
                  AND asg.user_id = ?
            )
        """, (fields['material'], fields['marca'], fields['modelo'], fields['tipo'], user_id))
    else:
        conn.execute("DELETE FROM reviews WHERE asset_id = ?", (asset_id,))
    conn.commit()
    conn.close()


def delete_review_single(asset_id):
    """Remove apenas a avaliação deste bem, sem cascata para similares."""
    conn = get_db()
    conn.execute("DELETE FROM reviews WHERE asset_id = ?", (asset_id,))
    conn.commit()
    conn.close()


def delete_user(user_id):
    """Remove o servidor: apaga as avaliações feitas por ele (bens voltam a pendentes),
    libera assignments e apaga o user."""
    conn = get_db()
    conn.execute("DELETE FROM reviews WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM offline_checkouts WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM assignments WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()


def admin_delete_review(asset_id, admin_id, target_user_id, justificativa):
    """Admin remove uma avaliação específica (sem cascata de grupo) e registra no audit_log."""
    now = datetime.utcnow().isoformat()
    conn = get_db()
    conn.execute("DELETE FROM reviews WHERE asset_id = ?", (asset_id,))
    conn.execute("""
        INSERT INTO audit_log (action, asset_id, admin_id, target_user_id, justificativa, created_at)
        VALUES ('undo_review', ?, ?, ?, ?, ?)
    """, (asset_id, admin_id, target_user_id, justificativa, now))
    conn.commit()
    conn.close()


def admin_delete_review_group(asset_id, admin_id, target_user_id, justificativa):
    """Admin remove todas as avaliações do grupo do servidor e registra cada remoção no audit_log."""
    now = datetime.utcnow().isoformat()
    conn = get_db()
    fields = conn.execute(
        "SELECT material, marca, modelo, tipo FROM assets WHERE id = ?", (asset_id,)
    ).fetchone()
    if fields and fields['material'] and fields['marca'] and fields['modelo']:
        group_ids = conn.execute("""
            SELECT a.id FROM assets a
            JOIN assignments asg ON a.id = asg.asset_id
            JOIN reviews r ON a.id = r.asset_id
            WHERE a.material = ? AND a.marca = ? AND a.modelo = ?
              AND COALESCE(a.tipo, '') = COALESCE(?, '')
              AND asg.user_id = ?
        """, (fields['material'], fields['marca'], fields['modelo'],
              fields['tipo'], target_user_id)).fetchall()
        ids = [row['id'] for row in group_ids]
    else:
        ids = [asset_id]
    for aid in ids:
        conn.execute("DELETE FROM reviews WHERE asset_id = ?", (aid,))
        conn.execute("""
            INSERT INTO audit_log (action, asset_id, admin_id, target_user_id, justificativa, created_at)
            VALUES ('undo_review', ?, ?, ?, ?, ?)
        """, (aid, admin_id, target_user_id, justificativa, now))
    conn.commit()
    conn.close()


def get_unique_count_by_planilha():
    """Grupos únicos por planilha. Chave: tipo + material + marca + modelo (assets incompletos contam 1 cada)."""
    conn = get_db()
    rows = conn.execute("""
        SELECT planilha, COUNT(DISTINCT
            CASE WHEN material IS NOT NULL AND marca IS NOT NULL AND modelo IS NOT NULL
                 THEN COALESCE(tipo, '') || '~~' || material || '~~' || marca || '~~' || modelo
                 ELSE CAST(id AS TEXT)
            END) AS unicos
        FROM assets
        GROUP BY planilha
        ORDER BY planilha
    """).fetchall()
    conn.close()
    return {r['planilha']: r['unicos'] for r in rows}


def get_unique_unassigned_by_planilha():
    """Grupos únicos não distribuídos por planilha."""
    conn = get_db()
    rows = conn.execute("""
        SELECT a.planilha, COUNT(DISTINCT
            CASE WHEN a.material IS NOT NULL AND a.marca IS NOT NULL AND a.modelo IS NOT NULL
                 THEN COALESCE(a.tipo, '') || '~~' || a.material || '~~' || a.marca || '~~' || a.modelo
                 ELSE CAST(a.id AS TEXT)
            END) AS unicos
        FROM assets a
        LEFT JOIN assignments asg ON a.id = asg.asset_id
        WHERE asg.asset_id IS NULL
        GROUP BY a.planilha
        ORDER BY a.planilha
    """).fetchall()
    conn.close()
    return {r['planilha']: r['unicos'] for r in rows}


# ── Progress ───────────────────────────────────────────────────────────────

def get_global_progress():
    conn = get_db()
    total = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    principais = conn.execute("SELECT COUNT(*) FROM assets WHERE tipo IS NULL").fetchone()[0]
    reviewed = conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
    unassigned = conn.execute("""
        SELECT COUNT(*) FROM assets a
        LEFT JOIN assignments asg ON a.id = asg.asset_id
        WHERE asg.asset_id IS NULL
    """).fetchone()[0]
    conn.close()
    return {"total": total, "principais": principais, "reviewed": reviewed, "unassigned": unassigned}


def get_user_progress(user_id):
    conn = get_db()
    total = conn.execute(
        "SELECT COUNT(*) FROM assignments WHERE user_id = ?", (user_id,)
    ).fetchone()[0]
    reviewed = conn.execute("""
        SELECT COUNT(*) FROM reviews r
        JOIN assignments asg ON r.asset_id = asg.asset_id
        WHERE asg.user_id = ?
    """, (user_id,)).fetchone()[0]
    conn.close()
    return {"total": total, "reviewed": reviewed}


def get_all_users_progress():
    conn = get_db()
    rows = conn.execute("""
        SELECT u.id, u.name,
               COUNT(asg.asset_id)  AS total,
               COUNT(r.id)          AS reviewed
        FROM users u
        LEFT JOIN assignments asg ON u.id = asg.user_id
        LEFT JOIN reviews r ON asg.asset_id = r.asset_id
        WHERE u.role = 'servidor'
        GROUP BY u.id
        ORDER BY u.name
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_progress_by_planilha():
    conn = get_db()
    rows = conn.execute("""
        SELECT a.planilha,
               COUNT(a.id) AS total,
               SUM(CASE WHEN a.tipo IS NULL THEN 1 ELSE 0 END) AS principais,
               SUM(CASE WHEN a.tipo IS NOT NULL THEN 1 ELSE 0 END) AS agregacoes,
               COUNT(r.id) AS reviewed
        FROM assets a
        LEFT JOIN reviews r ON a.id = r.asset_id
        GROUP BY a.planilha
        ORDER BY a.planilha
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_reviews_for_report(user_id=None):
    """Bens já avaliados (com dados do bem, da avaliação e do avaliador),
    para geração do relatório PDF. Se user_id for informado, restringe às
    avaliações feitas por aquele servidor."""
    conn = get_db()
    if user_id is None:
        rows = conn.execute("""
            SELECT a.nrp, a.planilha, a.material, a.marca, a.modelo, a.tipo,
                   r.valor_mercado, r.metodologia, r.ipca_percentual, r.observacao, r.referencia_preco, r.origem,
                   r.acervo_ref,
                   r.screenshot_path, r.screenshot_paths, r.user_id, r.updated_at,
                   u.name AS avaliador
            FROM reviews r
            JOIN assets a ON a.id = r.asset_id
            LEFT JOIN users u ON u.id = r.user_id
            ORDER BY a.planilha, a.material, a.marca, a.modelo, r.updated_at
        """).fetchall()
    else:
        rows = conn.execute("""
            SELECT a.nrp, a.planilha, a.material, a.marca, a.modelo, a.tipo,
                   r.valor_mercado, r.metodologia, r.ipca_percentual, r.observacao, r.referencia_preco, r.origem,
                   r.acervo_ref,
                   r.screenshot_path, r.screenshot_paths, r.user_id, r.updated_at,
                   u.name AS avaliador
            FROM reviews r
            JOIN assets a ON a.id = r.asset_id
            LEFT JOIN users u ON u.id = r.user_id
            WHERE r.user_id = ?
            ORDER BY a.planilha, a.material, a.marca, a.modelo, r.updated_at
        """, (user_id,)).fetchall()
    conn.close()

    result = []
    for r in rows:
        d = dict(r)
        d['acervo_ref'] = json.loads(d['acervo_ref']) if d.get('acervo_ref') else []
        raw_paths = d.pop('screenshot_paths')
        single_path = d.pop('screenshot_path')
        if raw_paths:
            d['screenshot_paths'] = json.loads(raw_paths)
        elif single_path:
            d['screenshot_paths'] = [single_path]
        else:
            d['screenshot_paths'] = []
        result.append(d)
    return result


# ── Pacote offline ─────────────────────────────────────────────────────────

def get_pending_groups_for_user(user_id):
    """Grupos de bens pendentes (sem avaliação) atribuídos ao servidor, para o pacote
    offline. A chave segue a da propagação em save_review (tipo+material+marca+modelo,
    sem planilha); bens sem material/marca/modelo completos são grupos individuais.
    Retorna lista de dicts: rep (bem representante, menor id), asset_ids, nrps, planilhas."""
    conn = get_db()
    rows = conn.execute("""
        SELECT a.*
        FROM assets a
        JOIN assignments asg ON a.id = asg.asset_id
        WHERE asg.user_id = ?
          AND a.id NOT IN (SELECT asset_id FROM reviews)
        ORDER BY a.planilha, a.row_index
    """, (user_id,)).fetchall()
    conn.close()
    groups = {}
    for r in rows:
        if r['material'] and r['marca'] and r['modelo']:
            key = (r['tipo'] or '', r['material'], r['marca'], r['modelo'])
        else:
            key = ('#', r['id'])
        g = groups.get(key)
        if g is None:
            g = groups[key] = {'rep': dict(r), 'asset_ids': [], 'nrps': [], 'planilhas': []}
        g['asset_ids'].append(r['id'])
        g['nrps'].append(r['nrp'])
        if r['planilha'] not in g['planilhas']:
            g['planilhas'].append(r['planilha'])
        if r['id'] < g['rep']['id']:
            g['rep'] = dict(r)
    return list(groups.values())


def get_user_group_state(asset_id, user_id):
    """Situação, para o servidor, do grupo ao qual o bem pertence, considerando apenas
    os bens do grupo atribuídos a ele. Retorna None se o bem não existe, senão
    {'assigned': n, 'pending_ids': [...], 'reviews': [dicts]}."""
    conn = get_db()
    f = conn.execute(
        "SELECT material, marca, modelo, tipo FROM assets WHERE id = ?", (asset_id,)
    ).fetchone()
    if not f:
        conn.close()
        return None
    if f['material'] and f['marca'] and f['modelo']:
        rows = conn.execute("""
            SELECT a.id, r.asset_id AS reviewed, r.user_id AS review_user_id,
                   r.valor_mercado, r.origem
            FROM assets a
            JOIN assignments asg ON a.id = asg.asset_id
            LEFT JOIN reviews r ON r.asset_id = a.id
            WHERE a.material = ? AND a.marca = ? AND a.modelo = ?
              AND COALESCE(a.tipo, '') = COALESCE(?, '')
              AND asg.user_id = ?
            ORDER BY a.id
        """, (f['material'], f['marca'], f['modelo'], f['tipo'], user_id)).fetchall()
    else:
        rows = conn.execute("""
            SELECT a.id, r.asset_id AS reviewed, r.user_id AS review_user_id,
                   r.valor_mercado, r.origem
            FROM assets a
            JOIN assignments asg ON a.id = asg.asset_id
            LEFT JOIN reviews r ON r.asset_id = a.id
            WHERE a.id = ? AND asg.user_id = ?
        """, (asset_id, user_id)).fetchall()
    conn.close()
    return {
        'assigned': len(rows),
        'pending_ids': [r['id'] for r in rows if r['reviewed'] is None],
        'reviews': [dict(r) for r in rows if r['reviewed'] is not None],
    }


def set_offline_checkout(user_id, asset_ids):
    """Marca os bens como em avaliação offline pelo servidor, substituindo a marcação
    anterior dele (o pacote mais recente reflete a situação atual)."""
    now = datetime.utcnow().isoformat()
    conn = get_db()
    conn.execute("DELETE FROM offline_checkouts WHERE user_id = ?", (user_id,))
    conn.executemany(
        "INSERT OR REPLACE INTO offline_checkouts (asset_id, user_id, created_at) VALUES (?,?,?)",
        [(aid, user_id, now) for aid in asset_ids]
    )
    conn.commit()
    conn.close()


def clear_offline_checkout(user_id):
    """Libera a marcação offline do servidor. Retorna quantos bens foram liberados."""
    conn = get_db()
    conn.execute("DELETE FROM offline_checkouts WHERE user_id = ?", (user_id,))
    count = conn.execute("SELECT changes()").fetchone()[0]
    conn.commit()
    conn.close()
    return count


def get_offline_checkout_summary():
    """{user_id: {'assets': n, 'since': iso}} dos servidores com bens pendentes em
    avaliação offline."""
    conn = get_db()
    rows = conn.execute("""
        SELECT user_id, COUNT(*) AS assets, MIN(created_at) AS since
        FROM offline_checkouts
        WHERE asset_id NOT IN (SELECT asset_id FROM reviews)
        GROUP BY user_id
    """).fetchall()
    conn.close()
    return {r['user_id']: {'assets': r['assets'], 'since': r['since']} for r in rows}


def is_offline_checkout(asset_id, user_id):
    conn = get_db()
    row = conn.execute(
        "SELECT 1 FROM offline_checkouts WHERE asset_id = ? AND user_id = ?", (asset_id, user_id)
    ).fetchone()
    conn.close()
    return row is not None


def log_admin_action(action, admin_id, justificativa):
    """Registra no audit_log uma ação administrativa que não é sobre um bem específico."""
    conn = get_db()
    conn.execute("""
        INSERT INTO audit_log (action, asset_id, admin_id, target_user_id,
                               justificativa, created_at)
        VALUES (?, NULL, ?, NULL, ?, ?)
    """, (action, admin_id, justificativa, datetime.utcnow().isoformat()))
    conn.commit()
    conn.close()


# ── Importação do SIGMAS ───────────────────────────────────────────────────
# Bens principais e agregações extraídos do Relatório genérico (sigmas_extracao.py).

def get_asset_count_by_nd_tipo():
    """{natureza_despesa: {'principais': n, 'agregacoes': n, 'sigmas': n}} dos bens no
    sistema ('sigmas' = quantos vieram da importação do SIGMAS)."""
    conn = get_db()
    rows = conn.execute("""
        SELECT natureza_despesa,
               SUM(CASE WHEN tipo IS NULL THEN 1 ELSE 0 END),
               SUM(CASE WHEN tipo IS NOT NULL THEN 1 ELSE 0 END),
               SUM(CASE WHEN fonte = 'sigmas' THEN 1 ELSE 0 END)
        FROM assets GROUP BY natureza_despesa
    """).fetchall()
    conn.close()
    return {r[0]: {'principais': r[1] or 0, 'agregacoes': r[2] or 0, 'sigmas': r[3] or 0}
            for r in rows}


def chave_agregacao(b):
    """Identifica uma agregação: NRP do bem principal + material + marca + modelo
    (agregações iguais do mesmo bem aparecem repetidas e são contadas)."""
    return (b.get('nrp'), b.get('material'), b.get('marca'), b.get('modelo'))


def get_agregacao_counts(conn):
    """{chave_agregacao: quantidade} das agregações já cadastradas."""
    from collections import Counter
    return Counter({
        (r['nrp'], r['material'], r['marca'], r['modelo']): r['n']
        for r in conn.execute("""
            SELECT nrp, material, marca, modelo, COUNT(*) AS n FROM assets
            WHERE tipo IS NOT NULL GROUP BY nrp, material, marca, modelo
        """)
    })


def get_planilha_for_nd(nd):
    """Nome da planilha que já agrupa os bens desta ND no sistema (a mais usada), ou None."""
    conn = get_db()
    row = conn.execute("""
        SELECT planilha FROM assets WHERE natureza_despesa = ?
        GROUP BY planilha ORDER BY COUNT(*) DESC LIMIT 1
    """, (str(nd),)).fetchone()
    conn.close()
    return row[0] if row else None


def get_assets_for_nd(nd):
    """Bens (principais e agregações) da ND no sistema, com a indicação de avaliado."""
    conn = get_db()
    rows = conn.execute("""
        SELECT a.id, a.nrp, a.tipo, a.material, a.marca, a.modelo, a.data_tombamento,
               a.valor_contabil, a.valor_atual, r.id IS NOT NULL AS avaliado
        FROM assets a LEFT JOIN reviews r ON r.asset_id = a.id
        WHERE a.natureza_despesa = ?
        ORDER BY a.id
    """, (str(nd),)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _sigmas_context(conn):
    """Estado atual usado para classificar bens vindos do SIGMAS:
    - nrps: NRPs de bens principais já cadastrados (qualquer ND);
    - agregacoes: {chave_agregacao: quantidade} das agregações já cadastradas;
    - reviewed: (tipo, material, marca, modelo) -> avaliação mais recente do grupo
      (asset_id de origem, user_id, metodologia);
    - pending_user: (tipo, material, marca, modelo) -> servidor com bens pendentes do grupo.
    A chave de grupo é a mesma da propagação de save_review (sem planilha; tipo ''
    para bem principal)."""
    nrps = {r[0] for r in conn.execute("SELECT nrp FROM assets WHERE tipo IS NULL")}
    reviewed = {}
    for r in conn.execute("""
        SELECT COALESCE(a.tipo, '') AS tipo, a.material, a.marca, a.modelo,
               r.asset_id, r.user_id, r.metodologia
        FROM assets a JOIN reviews r ON r.asset_id = a.id
        WHERE a.material IS NOT NULL AND a.marca IS NOT NULL AND a.modelo IS NOT NULL
        ORDER BY r.updated_at
    """):
        reviewed[(r['tipo'], r['material'], r['marca'], r['modelo'])] = {
            'asset_id': r['asset_id'], 'user_id': r['user_id'],
            'metodologia': r['metodologia'] or 'M1',
        }
    pending_user = {}
    for r in conn.execute("""
        SELECT COALESCE(a.tipo, '') AS tipo, a.material, a.marca, a.modelo, asg.user_id
        FROM assets a
        JOIN assignments asg ON asg.asset_id = a.id
        LEFT JOIN reviews r ON r.asset_id = a.id
        WHERE r.id IS NULL
          AND a.material IS NOT NULL AND a.marca IS NOT NULL AND a.modelo IS NOT NULL
    """):
        pending_user.setdefault((r['tipo'], r['material'], r['marca'], r['modelo']),
                                r['user_id'])
    return {'nrps': nrps, 'agregacoes': get_agregacao_counts(conn),
            'reviewed': reviewed, 'pending_user': pending_user}


def get_sigmas_context():
    conn = get_db()
    try:
        return _sigmas_context(conn)
    finally:
        conn.close()


def _excluir_bens(conn, ids):
    """Apaga os bens `ids` com as avaliações, atribuições e reservas offline (sem commit).
    Devolve (bens excluídos, avaliações excluídas)."""
    removidos = avaliados = 0
    for i in range(0, len(ids), 500):
        lote = ids[i:i + 500]
        marcas = ','.join('?' * len(lote))
        avaliados += conn.execute(
            f"DELETE FROM reviews WHERE asset_id IN ({marcas})", lote).rowcount
        conn.execute(f"DELETE FROM assignments WHERE asset_id IN ({marcas})", lote)
        conn.execute(f"DELETE FROM offline_checkouts WHERE asset_id IN ({marcas})", lote)
        removidos += conn.execute(
            f"DELETE FROM assets WHERE id IN ({marcas})", lote).rowcount
    return removidos, avaliados


def get_sigmas_import_summary(nd):
    """Resumo dos bens da ND importados do SIGMAS (fonte='sigmas') e dos vindos de
    planilha Excel, que não são afetados pela exclusão da importação."""
    conn = get_db()
    r = conn.execute("""
        SELECT COUNT(*) AS total,
               COALESCE(SUM(a.tipo IS NULL), 0) AS principais,
               COALESCE(SUM(a.tipo IS NOT NULL), 0) AS agregacoes,
               COALESCE(SUM(r.id IS NOT NULL), 0) AS avaliados,
               COALESCE(SUM(r.id IS NULL AND EXISTS (
                   SELECT 1 FROM assignments s WHERE s.asset_id = a.id)), 0) AS distribuidos,
               COALESCE(SUM(EXISTS (
                   SELECT 1 FROM offline_checkouts o WHERE o.asset_id = a.id)), 0) AS offline
        FROM assets a LEFT JOIN reviews r ON r.asset_id = a.id
        WHERE a.natureza_despesa = ? AND a.fonte = 'sigmas'
    """, (str(nd),)).fetchone()
    resumo = dict(r)
    resumo['excel'] = conn.execute(
        "SELECT COUNT(*) FROM assets WHERE natureza_despesa = ? AND fonte IS NULL",
        (str(nd),)).fetchone()[0]
    resumo['planilhas'] = [row[0] for row in conn.execute(
        "SELECT DISTINCT planilha FROM assets WHERE natureza_despesa = ? AND fonte = 'sigmas'",
        (str(nd),))]
    conn.close()
    return resumo


def delete_sigmas_import(nd, admin_id, justificativa=None):
    """Exclui todos os bens da ND importados do SIGMAS (com avaliações, atribuições e
    reservas offline) numa transação e registra 'excluir_importacao_sigmas' no audit_log.
    Bens vindos de planilha Excel (fonte NULL) são mantidos."""
    conn = get_db()
    try:
        ids = [r[0] for r in conn.execute(
            "SELECT id FROM assets WHERE natureza_despesa = ? AND fonte = 'sigmas'", (str(nd),))]
        removidos, avaliados = _excluir_bens(conn, ids)
        if removidos:
            texto = (f"ND {nd}: importação do SIGMAS excluída — {removidos} bem(ns), "
                     f"{avaliados} avaliado(s)")
            if justificativa:
                texto += f". Justificativa: {justificativa}"
            conn.execute("""
                INSERT INTO audit_log (action, asset_id, admin_id, target_user_id,
                                       justificativa, created_at)
                VALUES ('excluir_importacao_sigmas', NULL, ?, NULL, ?, ?)
            """, (admin_id, texto, datetime.utcnow().isoformat()))
        conn.commit()
        return {'removidos': removidos, 'removidos_avaliados': avaliados}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def insert_sigmas_assets(planilha, itens, admin_id, descricao_log, remover=()):
    """Grava os bens classificados por sigmas_import.classificar() numa única transação.

    Cada item: {'bem': {...campos do bem...}, 'acao': 'copiar_avaliacao'|'atribuir'|'livre',
    'origem_asset_id': int|None, 'user_id': int|None}. Bens que já existirem no
    momento da gravação (principal com o mesmo NRP; agregação com a mesma
    chave_agregacao, uma por repetida) são ignorados. Retorna contagens por ação
    efetivamente feita.

    `remover`: bens (dicts com id e nrp) da ND que não estão mais na extração do
    SIGMAS (baixados, tombados depois da data de corte etc.). São excluídos na mesma
    transação, depois da inclusão (para que um bem novo ainda possa copiar a avaliação
    de um idêntico excluído), com avaliação, distribuição e reserva offline."""
    now = datetime.utcnow().isoformat()
    conn = get_db()
    try:
        existentes = {r[0] for r in conn.execute("SELECT nrp FROM assets WHERE tipo IS NULL")}
        agregacoes = get_agregacao_counts(conn)
        valid_users = {r[0] for r in conn.execute("SELECT id FROM users")}
        row_index = conn.execute(
            "SELECT COALESCE(MAX(row_index), 0) FROM assets WHERE planilha = ?", (planilha,)
        ).fetchone()[0]
        counts = {'inseridos': 0, 'agregacoes': 0, 'copiar_avaliacao': 0, 'atribuir': 0,
                  'livre': 0, 'ja_existentes': 0}
        for item in itens:
            b = item['bem']
            nrp = str(b['nrp'])
            if b.get('tipo'):
                chave = chave_agregacao(b)
                if agregacoes[chave] > 0:
                    agregacoes[chave] -= 1
                    counts['ja_existentes'] += 1
                    continue
            elif nrp in existentes:
                counts['ja_existentes'] += 1
                continue
            else:
                existentes.add(nrp)
            row_index += 1
            cur = conn.execute("""
                INSERT INTO assets
                    (planilha, row_index, natureza_despesa, material, nrp, tipo,
                     marca, modelo, data_tombamento, valor_contabil, valor_atual, fonte)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'sigmas')
            """, (planilha, row_index, str(b['natureza_despesa']), b.get('material'), nrp,
                  b.get('tipo'), b.get('marca'), b.get('modelo'), b.get('data_tombamento'),
                  b.get('valor_contabil'), b.get('valor_atual')))
            asset_id = cur.lastrowid
            counts['inseridos'] += 1
            if b.get('tipo'):
                counts['agregacoes'] += 1

            acao = item['acao']
            user_id = item.get('user_id') if item.get('user_id') in valid_users else None
            if acao == 'copiar_avaliacao':
                conn.execute("""
                    INSERT OR IGNORE INTO reviews
                        (asset_id, user_id, valor_mercado, screenshot_path, prices,
                         screenshot_paths, observacao, metodologia, ipca_percentual,
                         referencia_preco, origem, updated_at, acervo_ref)
                    SELECT ?, user_id, valor_mercado, screenshot_path, prices,
                           screenshot_paths, observacao, metodologia, ipca_percentual,
                           referencia_preco, origem, ?, acervo_ref
                    FROM reviews WHERE asset_id = ?
                """, (asset_id, now, item['origem_asset_id']))
            if acao in ('copiar_avaliacao', 'atribuir') and user_id:
                conn.execute(
                    "INSERT OR IGNORE INTO assignments (asset_id, user_id, assigned_at) "
                    "VALUES (?, ?, ?)", (asset_id, user_id, now))
            elif acao == 'atribuir':
                acao = 'livre'  # servidor do grupo não existe mais
            counts[acao] += 1

        if counts['inseridos']:
            conn.execute("""
                INSERT INTO audit_log (action, asset_id, admin_id, target_user_id,
                                       justificativa, created_at)
                VALUES ('importar_sigmas', NULL, ?, NULL, ?, ?)
            """, (admin_id, f"{descricao_log}: {counts['inseridos']} bem(ns) em '{planilha}'",
                  now))

        counts['removidos'], counts['removidos_avaliados'] = _excluir_bens(
            conn, [b['id'] for b in remover])
        if counts['removidos']:
            nrps = ', '.join(sorted({str(b['nrp']) for b in remover},
                                    key=lambda n: (len(n), n)))
            conn.execute("""
                INSERT INTO audit_log (action, asset_id, admin_id, target_user_id,
                                       justificativa, created_at)
                VALUES ('excluir_sigmas', NULL, ?, NULL, ?, ?)
            """, (admin_id, f"{descricao_log}: {counts['removidos']} bem(ns) fora da extração "
                            f"excluído(s) de '{planilha}' ({counts['removidos_avaliados']} "
                            f"avaliado(s)). NRPs: {nrps}", now))
        conn.commit()
        return counts
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
