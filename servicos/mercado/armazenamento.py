# -*- coding: utf-8 -*-
"""
Persistência do Módulo MERCADO (SQLite isolado).

Banco próprio em instance/mercado.db — não altera o banco do CRM.
Guarda:
- espelho do catálogo oficial (PDM de materiais e itens de serviços);
- consultas realizadas e o estado de cada bloco anual;
- registros normalizados (com chave de deduplicação, isolamento de anomalias e curadoria manual);
- cache local de itens/resultados de compras do PNCP;
- itens de PCA (planejamento oficial);
- log de execução para rastreabilidade.

Cada operação abre sua própria conexão (WAL) para permitir uso concorrente
pelas threads do executor de consultas.
"""

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone

from . import config_mercado as cfg

_LOCK_SCHEMA = threading.Lock()
_SCHEMA_PRONTO = [False]

# Campos normalizados de um registro de contratação (ordem usada no INSERT).
CAMPOS_REGISTRO = [
    'consulta_id', 'ano', 'chave', 'fonte',
    'data', 'orgao', 'cnpj_orgao', 'unidade', 'codigo_uasg',
    'uf', 'municipio', 'codigo_municipio',
    'numero_contratacao', 'numero_controle_pncp',
    'modalidade', 'modalidade_codigo', 'modalidade_grupo', 'forma', 'poder', 'esfera',
    'descricao_item', 'descricao_detalhada',
    'codigo_catalogo', 'tipo_catalogo', 'pdm_codigo', 'pdm_nome',
    'classe_codigo', 'classe_nome',
    'quantidade', 'unidade_fornecimento', 'valor_unitario', 'valor_total',
    'fornecedor', 'cnpj_fornecedor', 'porte_fornecedor', 'marca',
    'situacao', 'link', 'objeto', 'dados_extra',
    'descartado', 'motivo_descarte',
]


def agora_iso():
    return datetime.now(timezone.utc).astimezone().strftime('%Y-%m-%d %H:%M:%S')


def garantir_diretorio():
    os.makedirs(cfg.INSTANCE_DIR, exist_ok=True)


def conectar():
    garantir_diretorio()
    conn = sqlite3.connect(cfg.DB_MERCADO, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA synchronous=NORMAL')
    conn.execute('PRAGMA foreign_keys=ON')
    return conn


DDL = """
CREATE TABLE IF NOT EXISTS catalogo_pdm (
    codigo_pdm INTEGER PRIMARY KEY,
    nome_pdm TEXT,
    codigo_classe INTEGER,
    nome_classe TEXT,
    codigo_grupo INTEGER,
    nome_grupo TEXT,
    ativo INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS catalogo_servico (
    codigo_servico INTEGER PRIMARY KEY,
    nome_servico TEXT,
    nome_secao TEXT,
    nome_divisao TEXT,
    nome_grupo TEXT,
    nome_classe TEXT,
    nome_subclasse TEXT,
    codigo_classe INTEGER,
    ativo INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS meta (
    chave TEXT PRIMARY KEY,
    valor TEXT
);

CREATE TABLE IF NOT EXISTS municipio (
    codigo_ibge INTEGER PRIMARY KEY,
    nome TEXT NOT NULL,
    nome_norm TEXT,
    uf TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_municipio_uf ON municipio (uf);
CREATE INDEX IF NOT EXISTS idx_municipio_nome ON municipio (nome_norm);

CREATE TABLE IF NOT EXISTS consulta (
    id TEXT PRIMARY KEY,
    termo TEXT NOT NULL,
    termo_norm TEXT,
    filtros TEXT,
    status TEXT DEFAULT 'criada',
    mensagem TEXT,
    criado_em TEXT,
    atualizado_em TEXT
);

CREATE TABLE IF NOT EXISTS bloco (
    consulta_id TEXT NOT NULL,
    ano INTEGER NOT NULL,
    inicio TEXT,
    fim TEXT,
    status TEXT DEFAULT 'aguardando',
    erro TEXT,
    tentativas INTEGER DEFAULT 0,
    total_registros INTEGER DEFAULT 0,
    api_total INTEGER,
    parcial INTEGER DEFAULT 0,
    meta TEXT,
    iniciado_em TEXT,
    concluido_em TEXT,
    PRIMARY KEY (consulta_id, ano)
);

CREATE TABLE IF NOT EXISTS registro (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    consulta_id TEXT NOT NULL,
    ano INTEGER NOT NULL,
    chave TEXT NOT NULL,
    fonte TEXT,
    data TEXT,
    orgao TEXT,
    cnpj_orgao TEXT,
    unidade TEXT,
    codigo_uasg TEXT,
    uf TEXT,
    municipio TEXT,
    codigo_municipio INTEGER,
    numero_contratacao TEXT,
    numero_controle_pncp TEXT,
    modalidade TEXT,
    modalidade_codigo INTEGER,
    modalidade_grupo TEXT,
    forma TEXT,
    poder TEXT,
    esfera TEXT,
    descricao_item TEXT,
    descricao_detalhada TEXT,
    codigo_catalogo INTEGER,
    tipo_catalogo TEXT,
    pdm_codigo TEXT,
    pdm_nome TEXT,
    classe_codigo INTEGER,
    classe_nome TEXT,
    quantidade REAL,
    unidade_fornecimento TEXT,
    valor_unitario REAL,
    valor_total REAL,
    fornecedor TEXT,
    cnpj_fornecedor TEXT,
    porte_fornecedor TEXT,
    marca TEXT,
    situacao TEXT,
    link TEXT,
    objeto TEXT,
    dados_extra TEXT,
    descartado INTEGER DEFAULT 0,
    motivo_descarte TEXT,
    UNIQUE (consulta_id, ano, chave)
);

CREATE INDEX IF NOT EXISTS idx_registro_consulta_ano ON registro (consulta_id, ano);
CREATE INDEX IF NOT EXISTS idx_registro_uf ON registro (consulta_id, uf);
CREATE INDEX IF NOT EXISTS idx_registro_modalidade ON registro (consulta_id, modalidade_codigo);
CREATE INDEX IF NOT EXISTS idx_registro_descartado ON registro (consulta_id, ano, descartado);

CREATE TABLE IF NOT EXISTS pncp_compra_itens (
    chave_compra TEXT PRIMARY KEY,
    cnpj TEXT NOT NULL,
    ano INTEGER NOT NULL,
    sequencial INTEGER NOT NULL,
    itens_json TEXT NOT NULL,
    total_itens INTEGER DEFAULT 0,
    atualizado_em TEXT
);

CREATE TABLE IF NOT EXISTS pca (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    consulta_id TEXT NOT NULL,
    ano_pca INTEGER,
    orgao TEXT,
    cnpj_orgao TEXT,
    unidade TEXT,
    codigo_classificacao TEXT,
    nome_classificacao TEXT,
    categoria TEXT,
    descricao TEXT,
    quantidade REAL,
    unidade_fornecimento TEXT,
    valor_total REAL,
    valor_unitario REAL,
    data_desejada TEXT,
    numero_item INTEGER,
    id_pca TEXT,
    codigo_item TEXT,
    UNIQUE (consulta_id, ano_pca, id_pca, numero_item)
);

CREATE INDEX IF NOT EXISTS idx_pca_consulta ON pca (consulta_id, ano_pca);

CREATE TABLE IF NOT EXISTS log_execucao (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    consulta_id TEXT,
    nivel TEXT,
    mensagem TEXT,
    detalhe TEXT,
    criado_em TEXT
);

CREATE INDEX IF NOT EXISTS idx_log_consulta ON log_execucao (consulta_id, criado_em);
"""


def iniciar_schema():
    if _SCHEMA_PRONTO[0]:
        return
    with _LOCK_SCHEMA:
        if _SCHEMA_PRONTO[0]:
            return
        conn = conectar()
        try:
            conn.executescript(DDL)
            _migrar(conn)
            conn.commit()
        finally:
            conn.close()
        _SCHEMA_PRONTO[0] = True


# Colunas adicionadas depois da primeira versão do banco.
COLUNAS_NOVAS = [
    ('registro', 'modalidade_grupo', 'TEXT'),
    ('registro', 'descartado', 'INTEGER DEFAULT 0'),
    ('registro', 'motivo_descarte', 'TEXT'),
]


def _migrar(conn):
    """Adiciona colunas ausentes em bancos criados por versões anteriores."""
    for tabela, coluna, tipo in COLUNAS_NOVAS:
        existentes = {linha['name'] for linha in conn.execute('PRAGMA table_info(%s)' % tabela)}
        if coluna not in existentes:
            try:
                conn.execute('ALTER TABLE %s ADD COLUMN %s %s' % (tabela, coluna, tipo))
            except sqlite3.OperationalError:
                pass


# ---------------------------------------------------------------------------
# META
# ---------------------------------------------------------------------------
def meta_obter(chave, padrao=None):
    iniciar_schema()
    conn = conectar()
    try:
        linha = conn.execute('SELECT valor FROM meta WHERE chave = ?', (chave,)).fetchone()
        return linha['valor'] if linha else padrao
    finally:
        conn.close()


def meta_definir(chave, valor):
    iniciar_schema()
    conn = conectar()
    try:
        conn.execute('INSERT INTO meta (chave, valor) VALUES (?, ?) '
                     'ON CONFLICT(chave) DO UPDATE SET valor = excluded.valor',
                     (chave, str(valor)))
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# CACHE LOCAL DE ITENS/RESULTADOS DO PNCP
# ---------------------------------------------------------------------------
def obter_cache_itens_pncp(cnpj, ano, sequencial):
    """Retorna lista de itens/resultados já cacheados para a compra ou None se não existir."""
    iniciar_schema()
    chave = '%s-%s-%s' % (str(cnpj), int(ano), int(sequencial))
    conn = conectar()
    try:
        linha = conn.execute(
            'SELECT itens_json FROM pncp_compra_itens WHERE chave_compra = ?',
            (chave,)
        ).fetchone()
        if not linha:
            return None
        return json.loads(linha['itens_json'] or '[]')
    except Exception:
        return None
    finally:
        conn.close()


def salvar_cache_itens_pncp(cnpj, ano, sequencial, itens):
    """Salva em cache local SQLite os itens/resultados abertos de uma compra do PNCP."""
    iniciar_schema()
    chave = '%s-%s-%s' % (str(cnpj), int(ano), int(sequencial))
    conn = conectar()
    try:
        conn.execute(
            'INSERT INTO pncp_compra_itens (chave_compra, cnpj, ano, sequencial, itens_json, total_itens, atualizado_em) '
            'VALUES (?, ?, ?, ?, ?, ?, ?) '
            'ON CONFLICT(chave_compra) DO UPDATE SET '
            'itens_json = excluded.itens_json, total_itens = excluded.total_itens, atualizado_em = excluded.atualizado_em',
            (chave, str(cnpj), int(ano), int(sequencial),
             json.dumps(itens or [], ensure_ascii=False), len(itens or []), agora_iso())
        )
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# CATÁLOGO
# ---------------------------------------------------------------------------
def salvar_pdm(linhas):
    iniciar_schema()
    conn = conectar()
    try:
        conn.executemany(
            'INSERT INTO catalogo_pdm (codigo_pdm, nome_pdm, codigo_classe, nome_classe, codigo_grupo, nome_grupo, ativo) '
            'VALUES (?, ?, ?, ?, ?, ?, 1) '
            'ON CONFLICT(codigo_pdm) DO UPDATE SET nome_pdm = excluded.nome_pdm, '
            'codigo_classe = excluded.codigo_classe, nome_classe = excluded.nome_classe, '
            'codigo_grupo = excluded.codigo_grupo, nome_grupo = excluded.nome_grupo',
            linhas)
        conn.commit()
    finally:
        conn.close()


def salvar_servicos(linhas):
    iniciar_schema()
    conn = conectar()
    try:
        conn.executemany(
            'INSERT INTO catalogo_servico (codigo_servico, nome_servico, nome_secao, nome_divisao, '
            'nome_grupo, nome_classe, nome_subclasse, codigo_classe, ativo) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1) '
            'ON CONFLICT(codigo_servico) DO UPDATE SET nome_servico = excluded.nome_servico, '
            'nome_secao = excluded.nome_secao, nome_divisao = excluded.nome_divisao, '
            'nome_grupo = excluded.nome_grupo, nome_classe = excluded.nome_classe, '
            'nome_subclasse = excluded.nome_subclasse',
            linhas)
        conn.commit()
    finally:
        conn.close()


def catalogo_contagens():
    iniciar_schema()
    conn = conectar()
    try:
        pdms = conn.execute('SELECT COUNT(*) c FROM catalogo_pdm').fetchone()['c']
        servicos = conn.execute('SELECT COUNT(*) c FROM catalogo_servico').fetchone()['c']
        return {'pdms': pdms, 'servicos': servicos}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# MUNICÍPIOS (cache da API de Localidades do IBGE)
# ---------------------------------------------------------------------------
def salvar_municipios(linhas):
    """linhas = [(codigo_ibge, nome, uf), ...]"""
    iniciar_schema()
    if not linhas:
        return 0
    from .catalogo import normalizar

    conn = conectar()
    try:
        conn.executemany(
            'INSERT INTO municipio (codigo_ibge, nome, nome_norm, uf) VALUES (?, ?, ?, ?) '
            'ON CONFLICT(codigo_ibge) DO UPDATE SET nome = excluded.nome, '
            'nome_norm = excluded.nome_norm, uf = excluded.uf',
            [(int(codigo), nome, normalizar(nome), (uf or '').upper()) for codigo, nome, uf in linhas])
        conn.commit()
        return len(linhas)
    finally:
        conn.close()


def ufs_com_municipios():
    iniciar_schema()
    conn = conectar()
    try:
        return {linha['uf'] for linha in conn.execute('SELECT DISTINCT uf FROM municipio')}
    finally:
        conn.close()


def buscar_municipios(termo_norm='', ufs=None, limite=40):
    iniciar_schema()
    where = []
    params = []
    if ufs:
        where.append('uf IN (%s)' % ', '.join('?' * len(ufs)))
        params.extend([u.upper() for u in ufs])
    if termo_norm:
        where.append('nome_norm LIKE ?')
        params.append('%' + termo_norm + '%')
    clausula = (' WHERE ' + ' AND '.join(where)) if where else ''
    conn = conectar()
    try:
        linhas = conn.execute(
            'SELECT codigo_ibge, nome, uf FROM municipio' + clausula +
            ' ORDER BY nome LIMIT ?', params + [int(limite)]).fetchall()
        return [{'codigo': linha['codigo_ibge'], 'nome': linha['nome'], 'uf': linha['uf']}
                for linha in linhas]
    finally:
        conn.close()


def catalogo_pdms():
    iniciar_schema()
    conn = conectar()
    try:
        return [dict(l) for l in conn.execute(
            'SELECT codigo_pdm, nome_pdm, codigo_classe, nome_classe, codigo_grupo, nome_grupo FROM catalogo_pdm')]
    finally:
        conn.close()


def catalogo_servicos():
    iniciar_schema()
    conn = conectar()
    try:
        return [dict(l) for l in conn.execute(
            'SELECT codigo_servico, nome_servico, nome_secao, nome_divisao, nome_grupo, nome_classe, '
            'nome_subclasse, codigo_classe FROM catalogo_servico')]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# CONSULTA E BLOCOS
# ---------------------------------------------------------------------------
def criar_consulta(consulta_id, termo, termo_norm, filtros):
    iniciar_schema()
    conn = conectar()
    try:
        momento = agora_iso()
        conn.execute('INSERT INTO consulta (id, termo, termo_norm, filtros, status, criado_em, atualizado_em) '
                     'VALUES (?, ?, ?, ?, ?, ?, ?)',
                     (consulta_id, termo, termo_norm, json.dumps(filtros, ensure_ascii=False),
                      'em_andamento', momento, momento))
        conn.commit()
    finally:
        conn.close()


def criar_blocos(consulta_id, periodos):
    iniciar_schema()
    conn = conectar()
    try:
        conn.executemany(
            'INSERT OR IGNORE INTO bloco (consulta_id, ano, inicio, fim, status) VALUES (?, ?, ?, ?, ?)',
            [(consulta_id, ano, inicio, fim, 'aguardando') for ano, (inicio, fim) in periodos.items()])
        conn.commit()
    finally:
        conn.close()


def atualizar_consulta(consulta_id, status=None, mensagem=None):
    iniciar_schema()
    conn = conectar()
    try:
        if status is not None:
            conn.execute('UPDATE consulta SET status = ?, atualizado_em = ? WHERE id = ?',
                         (status, agora_iso(), consulta_id))
        if mensagem is not None:
            conn.execute('UPDATE consulta SET mensagem = ?, atualizado_em = ? WHERE id = ?',
                         (mensagem, agora_iso(), consulta_id))
        conn.commit()
    finally:
        conn.close()


def obter_consulta(consulta_id):
    iniciar_schema()
    conn = conectar()
    try:
        linha = conn.execute('SELECT * FROM consulta WHERE id = ?', (consulta_id,)).fetchone()
        if not linha:
            return None
        dados = dict(linha)
        dados['filtros'] = json.loads(dados['filtros'] or '{}')
        return dados
    finally:
        conn.close()


def atualizar_bloco(consulta_id, ano, **campos):
    iniciar_schema()
    if not campos:
        return
    conn = conectar()
    try:
        sets = ', '.join('%s = ?' % k for k in campos)
        valores = list(campos.values()) + [consulta_id, ano]
        conn.execute('UPDATE bloco SET %s WHERE consulta_id = ? AND ano = ?' % sets, valores)
        conn.commit()
    finally:
        conn.close()


def obter_bloco(consulta_id, ano):
    iniciar_schema()
    conn = conectar()
    try:
        linha = conn.execute('SELECT * FROM bloco WHERE consulta_id = ? AND ano = ?',
                             (consulta_id, ano)).fetchone()
        if not linha:
            return None
        dados = dict(linha)
        dados['meta'] = json.loads(dados['meta'] or '{}')
        return dados
    finally:
        conn.close()


def listar_blocos(consulta_id):
    iniciar_schema()
    conn = conectar()
    try:
        linhas = conn.execute('SELECT * FROM bloco WHERE consulta_id = ? ORDER BY ano DESC',
                              (consulta_id,)).fetchall()
        saida = []
        for linha in linhas:
            dados = dict(linha)
            dados['meta'] = json.loads(dados['meta'] or '{}')
            saida.append(dados)
        return saida
    finally:
        conn.close()


def limpar_registros_bloco(consulta_id, ano):
    iniciar_schema()
    conn = conectar()
    try:
        conn.execute('DELETE FROM registro WHERE consulta_id = ? AND ano = ?', (consulta_id, ano))
        conn.commit()
    finally:
        conn.close()


def salvar_registros(consulta_id, ano, registros):
    """Grava registros normalizados aplicando deduplicação pela chave e preservando flag de anomalia/descarte."""
    iniciar_schema()
    if not registros:
        return 0
    conn = conectar()
    try:
        placeholders = ', '.join('?' * len(CAMPOS_REGISTRO))
        sql = ('INSERT INTO registro (%s) VALUES (%s) '
               'ON CONFLICT(consulta_id, ano, chave) DO NOTHING'
               % (', '.join(CAMPOS_REGISTRO), placeholders))
        valores = []
        for reg in registros:
            linha = []
            for campo in CAMPOS_REGISTRO:
                if campo == 'consulta_id':
                    linha.append(consulta_id)
                elif campo == 'ano':
                    linha.append(reg.get('ano') or ano)
                elif campo == 'descartado':
                    linha.append(1 if reg.get('descartado') else 0)
                elif campo == 'motivo_descarte':
                    motivo = reg.get('motivo_descarte')
                    linha.append(str(motivo).strip()[:200] if (reg.get('descartado') and motivo) else None)
                else:
                    linha.append(reg.get(campo))
            valores.append(tuple(linha))
        cursor = conn.executemany(sql, valores)
        conn.commit()
        return cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else len(valores)
    finally:
        conn.close()


def carregar_registros(consulta_id, ano=None, incluir_descartados=False):
    iniciar_schema()
    conn = conectar()
    try:
        filtro_ativo = '' if incluir_descartados else ' AND COALESCE(descartado, 0) = 0'
        if ano is None:
            linhas = conn.execute(
                'SELECT * FROM registro WHERE consulta_id = ?' + filtro_ativo + ' ORDER BY data DESC',
                (consulta_id,)
            ).fetchall()
        else:
            linhas = conn.execute(
                'SELECT * FROM registro WHERE consulta_id = ? AND ano = ?' + filtro_ativo + ' ORDER BY data DESC',
                (consulta_id, ano)
            ).fetchall()
        return [dict(l) for l in linhas]
    finally:
        conn.close()


def alternar_descarte_registro(registro_id, descartado=True, motivo=None):
    """Marca ou restaura um registro individual na curadoria manual e atualiza o total do bloco."""
    iniciar_schema()
    conn = conectar()
    try:
        linha = conn.execute(
            'SELECT id, consulta_id, ano FROM registro WHERE id = ?',
            (int(registro_id),)
        ).fetchone()
        if not linha:
            return None
        flag = 1 if descartado else 0
        motivo_txt = (str(motivo).strip()[:200] if motivo else None) if flag else None
        conn.execute(
            'UPDATE registro SET descartado = ?, motivo_descarte = ? WHERE id = ?',
            (flag, motivo_txt, int(registro_id))
        )
        ativos = conn.execute(
            'SELECT COUNT(*) c FROM registro WHERE consulta_id = ? AND ano = ? AND COALESCE(descartado, 0) = 0',
            (linha['consulta_id'], linha['ano'])
        ).fetchone()['c']
        conn.execute(
            'UPDATE bloco SET total_registros = ? WHERE consulta_id = ? AND ano = ?',
            (ativos, linha['consulta_id'], linha['ano'])
        )
        conn.commit()
        return {
            'id': int(registro_id),
            'consulta_id': linha['consulta_id'],
            'ano': linha['ano'],
            'descartado': bool(flag),
            'motivo_descarte': motivo_txt,
            'total_ativos_ano': ativos,
        }
    finally:
        conn.close()


def contar_ativos(consulta_id, ano=None):
    """Retorna quantos registros ativos (não descartados) existem na consulta/ano."""
    iniciar_schema()
    conn = conectar()
    try:
        if ano is None:
            row = conn.execute(
                'SELECT COUNT(*) c FROM registro WHERE consulta_id = ? AND COALESCE(descartado, 0) = 0',
                (consulta_id,)
            ).fetchone()
        else:
            row = conn.execute(
                'SELECT COUNT(*) c FROM registro WHERE consulta_id = ? AND ano = ? AND COALESCE(descartado, 0) = 0',
                (consulta_id, int(ano))
            ).fetchone()
        return int(row['c'] or 0)
    finally:
        conn.close()


def contar_descartados(consulta_id, ano=None):
    """Retorna quantos registros estão descartados (automáticos + manuais)."""
    iniciar_schema()
    conn = conectar()
    try:
        if ano is None:
            row = conn.execute(
                'SELECT COUNT(*) c FROM registro WHERE consulta_id = ? AND COALESCE(descartado, 0) = 1',
                (consulta_id,)
            ).fetchone()
        else:
            row = conn.execute(
                'SELECT COUNT(*) c FROM registro WHERE consulta_id = ? AND ano = ? AND COALESCE(descartado, 0) = 1',
                (consulta_id, int(ano))
            ).fetchone()
        return int(row['c'] or 0)
    finally:
        conn.close()


def resumo_descartes(consulta_id, ano=None):
    """Separa descartes automáticos por anomalia PNCP dos descartes manuais na auditoria."""
    iniciar_schema()
    conn = conectar()
    try:
        where = 'consulta_id = ? AND COALESCE(descartado, 0) = 1'
        params = [consulta_id]
        if ano is not None:
            where += ' AND ano = ?'
            params.append(int(ano))
        row = conn.execute(
            "SELECT COUNT(*) total, "
            "SUM(CASE WHEN COALESCE(motivo_descarte, '') LIKE 'Anomalia PNCP:%' THEN 1 ELSE 0 END) auto "
            "FROM registro WHERE " + where,
            params
        ).fetchone()
        total = int(row['total'] or 0)
        auto = int(row['auto'] or 0)
        return {
            'total': total,
            'automaticos': auto,
            'manuais': max(0, total - auto),
        }
    finally:
        conn.close()


def salvar_pca(consulta_id, itens):
    iniciar_schema()
    if not itens:
        return 0
    conn = conectar()
    try:
        campos = ['consulta_id', 'ano_pca', 'orgao', 'cnpj_orgao', 'unidade',
                  'codigo_classificacao', 'nome_classificacao', 'categoria', 'descricao',
                  'quantidade', 'unidade_fornecimento', 'valor_total', 'valor_unitario',
                  'data_desejada', 'numero_item', 'id_pca', 'codigo_item']
        sql = 'INSERT INTO pca (%s) VALUES (%s) ' \
              'ON CONFLICT(consulta_id, ano_pca, id_pca, numero_item) DO NOTHING' % (
                  ', '.join(campos), ', '.join('?' * len(campos)))
        valores = []
        for reg in itens:
            valores.append(tuple(consulta_id if c == 'consulta_id' else reg.get(c) for c in campos))
        cursor = conn.executemany(sql, valores)
        conn.commit()
        return cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else len(valores)
    finally:
        conn.close()


def carregar_pca(consulta_id):
    iniciar_schema()
    conn = conectar()
    try:
        return [dict(l) for l in conn.execute(
            'SELECT * FROM pca WHERE consulta_id = ? ORDER BY valor_total DESC', (consulta_id,))]
    finally:
        conn.close()


def registrar_log(consulta_id, mensagem, nivel='INFO', detalhe=None):
    iniciar_schema()
    conn = conectar()
    try:
        conn.execute('INSERT INTO log_execucao (consulta_id, nivel, mensagem, detalhe, criado_em) '
                     'VALUES (?, ?, ?, ?, ?)', (consulta_id, nivel, mensagem, detalhe, agora_iso()))
        conn.commit()
    finally:
        conn.close()


def listar_log(consulta_id, limite=200):
    iniciar_schema()
    conn = conectar()
    try:
        linhas = conn.execute(
            'SELECT nivel, mensagem, detalhe, criado_em FROM log_execucao '
            'WHERE consulta_id = ? ORDER BY id DESC LIMIT ?', (consulta_id, limite)).fetchall()
        return [dict(l) for l in linhas]
    finally:
        conn.close()


def consultas_recentes(limite=10):
    iniciar_schema()
    conn = conectar()
    try:
        linhas = conn.execute('SELECT id, termo, status, criado_em FROM consulta ORDER BY criado_em DESC LIMIT ?',
                              (limite,)).fetchall()
        return [dict(l) for l in linhas]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# TABELA PAGINADA (filtro/ordenação no banco)
# ---------------------------------------------------------------------------
COLUNAS_ORDENAVEIS = {
    'data': 'data', 'orgao': 'orgao', 'unidade': 'unidade', 'uf': 'uf',
    'municipio': 'municipio', 'numero_contratacao': 'numero_contratacao',
    'modalidade': 'modalidade', 'descricao_item': 'descricao_item',
    'quantidade': 'quantidade', 'unidade_fornecimento': 'unidade_fornecimento',
    'valor_unitario': 'valor_unitario', 'valor_total': 'valor_total',
    'fornecedor': 'fornecedor', 'cnpj_fornecedor': 'cnpj_fornecedor',
}

CAMPOS_BUSCA = ('orgao', 'unidade', 'descricao_item', 'fornecedor', 'municipio',
                'numero_contratacao', 'numero_controle_pncp', 'pdm_nome', 'classe_nome')


def _montar_filtro(consulta_id, ano, filtros):
    where = ['consulta_id = ?']
    params = [consulta_id]
    if ano is not None:
        where.append('ano = ?')
        params.append(int(ano))

    modo_desc = str(filtros.get('mostrar_descartados') or 'ativos').strip().lower()
    if modo_desc == 'somente':
        where.append('COALESCE(descartado, 0) = 1')
    elif modo_desc != 'todos':
        where.append('COALESCE(descartado, 0) = 0')

    termo = (filtros.get('q') or '').strip()
    if termo:
        where.append('(' + ' OR '.join('%s LIKE ?' % campo for campo in CAMPOS_BUSCA) + ')')
        params.extend(['%' + termo + '%'] * len(CAMPOS_BUSCA))

    if filtros.get('uf'):
        where.append('uf = ?')
        params.append(str(filtros['uf']).upper())
    if filtros.get('modalidade'):
        where.append('modalidade_grupo = ?')
        params.append(filtros['modalidade'])
    if filtros.get('municipio'):
        where.append('municipio LIKE ?')
        params.append('%' + str(filtros['municipio']) + '%')
    if filtros.get('orgao'):
        where.append('(orgao LIKE ? OR unidade LIKE ?)')
        params.extend(['%' + str(filtros['orgao']) + '%'] * 2)
    if filtros.get('valor_min') not in (None, ''):
        where.append('valor_total >= ?')
        params.append(float(filtros['valor_min']))
    if filtros.get('valor_max') not in (None, ''):
        where.append('valor_total <= ?')
        params.append(float(filtros['valor_max']))
    if filtros.get('data_ini'):
        where.append('data >= ?')
        params.append(str(filtros['data_ini']))
    if filtros.get('data_fim'):
        where.append('data <= ?')
        params.append(str(filtros['data_fim']))
    if filtros.get('fonte'):
        where.append('fonte LIKE ?')
        params.append('%' + str(filtros['fonte']) + '%')
    if filtros.get('com_link'):
        where.append("link IS NOT NULL AND link <> ''")

    return ' AND '.join(where), params


def consultar_tabela(consulta_id, ano=None, filtros=None, ordenar='data', direcao='desc',
                     pagina=1, por_pagina=25):
    """Consulta paginada com filtros e ordenação executados no SQLite."""
    iniciar_schema()
    filtros = filtros or {}
    where, params = _montar_filtro(consulta_id, ano, filtros)
    coluna = COLUNAS_ORDENAVEIS.get(ordenar, 'data')
    sentido = 'ASC' if str(direcao).lower() == 'asc' else 'DESC'
    pagina = max(1, int(pagina or 1))
    por_pagina = min(200, max(5, int(por_pagina or 25)))
    offset = (pagina - 1) * por_pagina

    conn = conectar()
    try:
        total = conn.execute('SELECT COUNT(*) c FROM registro WHERE ' + where, params).fetchone()['c']
        soma = conn.execute('SELECT COALESCE(SUM(valor_total), 0) v, COALESCE(SUM(quantidade), 0) q '
                            'FROM registro WHERE ' + where, params).fetchone()
        linhas = conn.execute(
            'SELECT * FROM registro WHERE ' + where +
            ' ORDER BY (%s IS NULL), %s %s LIMIT ? OFFSET ?' % (coluna, coluna, sentido),
            params + [por_pagina, offset]).fetchall()
        if ano is None:
            desc_count = conn.execute(
                'SELECT COUNT(*) c FROM registro WHERE consulta_id = ? AND COALESCE(descartado, 0) = 1',
                (consulta_id,)
            ).fetchone()['c']
        else:
            desc_count = conn.execute(
                'SELECT COUNT(*) c FROM registro WHERE consulta_id = ? AND ano = ? AND COALESCE(descartado, 0) = 1',
                (consulta_id, int(ano))
            ).fetchone()['c']
        return {
            'total': total,
            'total_descartados': int(desc_count or 0),
            'pagina': pagina,
            'por_pagina': por_pagina,
            'paginas': max(1, (total + por_pagina - 1) // por_pagina),
            'soma_valor': round(soma['v'] or 0, 2),
            'soma_quantidade': round(soma['q'] or 0, 2),
            'registros': [dict(l) for l in linhas],
        }
    finally:
        conn.close()


def facetas(consulta_id, ano=None):
    """Valores distintos para os filtros da tabela (UF, modalidade, fontes)."""
    iniciar_schema()
    conn = conectar()
    try:
        base = 'consulta_id = ? AND COALESCE(descartado, 0) = 0' + (' AND ano = ?' if ano is not None else '')
        params = [consulta_id] + ([int(ano)] if ano is not None else [])
        ufs = [l['uf'] for l in conn.execute(
            'SELECT DISTINCT uf FROM registro WHERE ' + base +
            " AND uf IS NOT NULL AND uf <> '' ORDER BY uf", params)]
        modalidades = [l['modalidade_grupo'] for l in conn.execute(
            'SELECT DISTINCT modalidade_grupo FROM registro WHERE ' + base +
            ' AND modalidade_grupo IS NOT NULL ORDER BY modalidade_grupo', params)]
        return {'ufs': ufs, 'modalidades': modalidades}
    finally:
        conn.close()


def estatisticas_fonte(consulta_id):
    """Telemetria do que foi efetivamente gravado, por ano e fonte."""
    iniciar_schema()
    conn = conectar()
    try:
        linhas = conn.execute(
            'SELECT ano, fonte, COUNT(*) itens, SUM(valor_total) valor FROM registro '
            'WHERE consulta_id = ? AND COALESCE(descartado, 0) = 0 '
            'GROUP BY ano, fonte ORDER BY ano DESC, itens DESC',
            (consulta_id,)).fetchall()
        return [dict(l) for l in linhas]
    finally:
        conn.close()