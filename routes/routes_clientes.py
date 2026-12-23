import re
import os
import json
from flask import (
    Blueprint,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    session,
    Response,
    current_app,
    jsonify
)
from database import get_db
from datetime import datetime, timedelta
from drive_service import criar_pasta_drive, fazer_upload_arquivo_drive

# Integração CNPJ / CNAEs / IA
from servico_pncp import consultar_cnpj
from servicos.ia_gemini import gerar_segmentos_e_termos_ia

clientes_bp = Blueprint('clientes', __name__)


# ----------------- MAPEAMENTO DE PASTAS PARA O CHECKLIST -----------------

MAPA_PASTAS_CHECKLIST = {
    "Contrato Social / Estatuto / Requerimento / CCMEI": "01 - HABILITAÇÃO JURÍDICA",
    "Cartão do CNPJ atualizado": "01 - HABILITAÇÃO JURÍDICA",
    "Documentos de Identificação (RG/CPF ou CNH)": "01 - HABILITAÇÃO JURÍDICA",
    "Procuração (em caso de representação)": "01 - HABILITAÇÃO JURÍDICA",
    "Alvarás e/ou autorização/registro de funcionamento": "01 - HABILITAÇÃO JURÍDICA",
    "Inscrição Estadual e/ou Municipal": "02 - REGULARIDADE FISCAL E TRABALHISTA",
    "Certidão Federal / PGFN / INSS": "02 - REGULARIDADE FISCAL E TRABALHISTA",
    "Certidão Negativa de Débitos Estaduais": "02 - REGULARIDADE FISCAL E TRABALHISTA",
    "Certidão Negativa de Débitos Municipais": "02 - REGULARIDADE FISCAL E TRABALHISTA",
    "CRF — FGTS (Caixa Econômica)": "02 - REGULARIDADE FISCAL E TRABALHISTA",
    "CNDT — Débitos Trabalhistas": "02 - REGULARIDADE FISCAL E TRABALHISTA",
    "Declaração Art. 7º, XXXIII (Menoridade)": "02 - REGULARIDADE FISCAL E TRABALHISTA",
    "Balanço Patrimonial e DRE (2 últimos anos)": "03 - QUALIFICAÇÃO ECONÔMICO-FINANCEIRA",
    "Demonstração de Índices de Liquidez": "03 - QUALIFICAÇÃO ECONÔMICO-FINANCEIRA",
    "Capital Social ou Patrimônio Líquido Mínimo": "03 - QUALIFICAÇÃO ECONÔMICO-FINANCEIRA",
    "Certidão Negativa de Falência / Recuperação": "03 - QUALIFICAÇÃO ECONÔMICO-FINANCEIRA",
    "Atestado(s) de Capacidade Técnica Operacional": "04 - QUALIFICAÇÃO TÉCNICA",
    "CAT / ART / RRT (se aplicável)": "04 - QUALIFICAÇÃO TÉCNICA",
    "Comprovação de Vínculo do Profissional": "04 - QUALIFICAÇÃO TÉCNICA",
    "Certidão de Registro no Conselho Profissional": "04 - QUALIFICAÇÃO TÉCNICA",
    "Declaração de Vistoria Local ou Conhecimento": "04 - QUALIFICAÇÃO TÉCNICA",
    "Relação da equipe técnica e aparelhamento": "04 - QUALIFICAÇÃO TÉCNICA",
    "Declaração de Pleno Atendimento à Habilitação": "05 - DECLARAÇÕES",
    "Enquadramento ME/EPP/MEI (LC 123/2006)": "05 - DECLARAÇÕES",
    "Reserva de Cargos PCD (se 100+ empregados)": "05 - DECLARAÇÕES",
    "Custos integrais de proposta e operacionais": "05 - DECLARAÇÕES",
    "Inexistência de fatos impeditivos / Idoneidade": "05 - DECLARAÇÕES",
    "Não utilização de trabalho infantil / escravo": "05 - DECLARAÇÕES",
    "Proposta Comercial / Planilha de Preços": "06 - PROPOSTA DE PREÇOS",
    "Garantia da Proposta (se exigida)": "06 - PROPOSTA DE PREÇOS",
    "Catálogos, Pastas Técnicas ou Amostras": "06 - PROPOSTA DE PREÇOS"
}


# -------------------------------------------------------------------------
# CHECKLISTS DAS FASES
# -------------------------------------------------------------------------

CHECKLISTS_FASES = {
    'Fase 01 - Prospecção': [
        'Identificação de editais em portais (PNCP, Comprasnet, licitações locais)',
        'Análise preliminar de viabilidade comercial e financeira',
        'Cadastro inicial do cliente e criação da pasta no Google Drive',
        'Alinhamento de expectativas e definição de escopo com o decisor'
    ],
    'Fase 02 - Credenciamento e Habilitação': [
        'Verificação de regularidade fiscal federal, estadual e municipal',
        'Verificação de regularidade trabalhista (CNDT) e FGTS',
        'Cadastramento/Atualização em sistemas de compras (SICAF, Comprasnet, Licitanet, etc.)',
        'Montagem da pasta de documentos habilitatórios obrigatórios'
    ],
    'Fase 03 - Análise de Edital': [
        'Leitura minuciosa do edital e termo de referência (objeto, prazos e sanções)',
        'Identificação de exigências técnicas e habilitação restritivas',
        'Elaboração de eventuais pedidos de esclarecimento ou impugnações (se necessário)',
        'Definição da estratégia de precificação e margem de segurança'
    ],
    'Fase 04 - Formulação de Proposta': [
        'Preenchimento da proposta comercial nos moldes exigidos pelo edital',
        'Reunião de documentos de proposta de preço sem identificação (se aplicável)',
        'Validação de catálogos, planilhas de custos e atestados de capacidade técnica',
        'Revisão final executiva da proposta antes do envio'
    ],
    'Fase 05 - Disputa de Lances': [
        'Acompanhamento em tempo real da sessão pública de pregão eletrônico/presencial',
        'Monitoramento de lances e atuação tática no chat do pregoeiro',
        'Negociação de valores para melhoria da margem de lucro',
        'Envio da proposta readequadada após fase de lances'
    ],
    'Fase 06 - Fase Recursal': [
        'Intenção de recurso manifestada tempestivamente (se houver necessidade)',
        'Análise de habilitação e propostas de concorrentes (conforme o caso)',
        'Elaboração e protocolo de razões/contrarrazões recursais',
        'Acompanhamento de julgamento de recursos na instância administrativa'
    ],
    'Fase 07 - Homologação e Contrato': [
        'Verificação da homologação do certame e adjudicação do objeto',
        'Assinatura digital/física do termo de contrato ou ata de registro de preços',
        'Encaminhamento para execução, empenho e alinhamento de prazos fatais',
        'Arquivo final de documentos do contrato na estrutura definitiva do cliente'
    ]
}


# -------------------------------------------------------------------------
# SUBPASTAS DO GOOGLE DRIVE
# -------------------------------------------------------------------------

SUBPASTAS_DRIVE = {
    'Jurídica': '01 - HABILITAÇÃO JURÍDICA',
    'Fiscal': '02 - REGULARIDADE FISCAL E TRABALHISTA',
    'Financeira': '03 - QUALIFICAÇÃO ECONÔMICO-FINANCEIRA',
    'Tecnica': '04 - QUALIFICAÇÃO TÉCNICA',
    'Declaracoes': '05 - DECLARAÇÕES',
    'Propostas': '06 - PROPOSTA DE PREÇOS',
    'Licitacoes': '07 - LICITAÇÕES'
}


# -------------------------------------------------------------------------
# PLANOS E FRANQUIA DE SEGMENTOS (Apresentação e Contrato 2026)
# -------------------------------------------------------------------------

PLANOS_SEGMENTOS = {
    'Essencial': 1,
    'Pro': 2,
    'Prime': 3,
}


def calcular_limite_segmentos(plano, adicionais=0):
    """Retorna o total de segmentos monitoráveis conforme plano + adicionais."""
    base = PLANOS_SEGMENTOS.get(plano or 'Essencial', 1)
    try:
        extras = max(0, int(adicionais or 0))
    except (TypeError, ValueError):
        extras = 0
    return base + extras


def sincronizar_palavras_cliente_dos_segmentos(db, cliente_id):
    """
    Atualiza clientes.palavras_chave e clientes.palavras_chave_servicos com a
    união dos segmentos ATIVOS do cliente (mantém compatibilidade com o Radar).
    """
    linhas = db.execute(
        """
        SELECT palavras_materiais, palavras_servicos
        FROM cliente_segmentos
        WHERE cliente_id = ? AND ativo = 1
        ORDER BY id ASC
        """,
        (cliente_id,)
    ).fetchall()

    materiais, servicos = [], []
    vistos_mat, vistos_serv = set(), set()

    for linha in linhas:
        for termo in (linha['palavras_materiais'] or '').split(','):
            t = termo.strip()
            chave = t.lower()
            if t and chave not in vistos_mat:
                vistos_mat.add(chave)
                materiais.append(t)
        for termo in (linha['palavras_servicos'] or '').split(','):
            t = termo.strip()
            chave = t.lower()
            if t and chave not in vistos_serv:
                vistos_serv.add(chave)
                servicos.append(t)

    mat_str = ', '.join(materiais)
    serv_str = ', '.join(servicos)

    db.execute(
        """
        UPDATE clientes
        SET palavras_chave = ?, palavras_chave_servicos = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (mat_str, serv_str, cliente_id)
    )
    return mat_str, serv_str


def carregar_segmentos_cliente(db, cliente_id):
    """Carrega os segmentos do cliente já com campos JSON decodificados."""
    linhas = db.execute(
        """
        SELECT id, nome, cnaes_relacionados, ativo,
               palavras_materiais, codigos_pdm,
               palavras_servicos, codigos_servico
        FROM cliente_segmentos
        WHERE cliente_id = ?
        ORDER BY ativo DESC, id ASC
        """,
        (cliente_id,)
    ).fetchall()

    saida = []
    for row in linhas:
        try:
            cnaes_rel = json.loads(row['cnaes_relacionados'] or '[]')
        except Exception:
            cnaes_rel = []
        try:
            cod_pdm = json.loads(row['codigos_pdm'] or '[]')
        except Exception:
            cod_pdm = []
        try:
            cod_serv = json.loads(row['codigos_servico'] or '[]')
        except Exception:
            cod_serv = []

        mat = (row['palavras_materiais'] or '').strip()
        serv = (row['palavras_servicos'] or '').strip()
        if mat and not serv:
            tipo_seg = 'Material'
        elif serv and not mat:
            tipo_seg = 'Serviço'
        elif not mat and not serv:
            tipo_seg = 'Material'
        else:
            tipo_seg = 'Misto'

        saida.append({
            'id': row['id'],
            'nome': row['nome'],
            'tipo': tipo_seg,
            'cnaes': cnaes_rel,
            'ativo': bool(row['ativo']),
            'palavras_materiais': mat,
            'codigos_pdm': cod_pdm,
            'palavras_servicos': serv,
            'codigos_servico': cod_serv,
        })
    return saida


# =========================================================================
# FUNÇÕES AUXILIARES
# =========================================================================

def sanitizar_nome(nome):
    return re.sub(r'[<>:"/\\|?*]', '', nome).strip()


def parse_valor(valor_str):
    if not valor_str:
        return 0.0

    try:
        if isinstance(valor_str, (int, float)):
            return float(valor_str)

        limpo = (
            str(valor_str)
            .replace('R$', '')
            .replace(' ', '')
            .replace('.', '')
            .replace(',', '.')
        )

        return float(limpo)

    except ValueError:
        return 0.0


def normalizar_cnpj(cnpj):
    """
    Remove pontuação e deixa somente os 14 dígitos do CNPJ.
    Retorna None caso o valor não seja um CNPJ válido em quantidade de dígitos.
    """
    if not cnpj:
        return None

    cnpj_limpo = re.sub(r'\D', '', str(cnpj))

    if len(cnpj_limpo) != 14:
        return None

    return cnpj_limpo


def garantir_schema_banco(db):
    """
    Garante que as estruturas adicionadas ao CRM existam,
    sem interferir nas tabelas já existentes.
    """
    try:
        # -------------------------------------------------------------
        # CHECKLIST
        # -------------------------------------------------------------
        colunas = [col[1] for col in db.execute("PRAGMA table_info(checklists)").fetchall()]

        if 'data_upload' not in colunas:
            db.execute("ALTER TABLE checklists ADD COLUMN data_upload DATE")
            db.commit()

        # -------------------------------------------------------------
        # CLIENTES (Incluindo Parâmetros Go/No-Go, Plano e Adicionais)
        # -------------------------------------------------------------
        colunas_cli = [col[1] for col in db.execute("PRAGMA table_info(clientes)").fetchall()]

        novas_colunas_clientes = {
            'palavras_chave': "TEXT",
            'palavras_chave_servicos': "TEXT",
            'cnaes_interesse': "TEXT",
            'regioes_interesse': "TEXT",
            'valor_minimo': "REAL DEFAULT 0",
            'valor_maximo': "REAL DEFAULT 0",
            'folego_caixa': "INTEGER DEFAULT 30",
            'margem_minima': "REAL DEFAULT 0.0",
            'limite_garantia': "REAL DEFAULT 0.0",
            'raio_prioritario': "TEXT",
            'raio_inviavel': "TEXT",
            'ilc': "REAL DEFAULT 1.0",
            'isg': "REAL DEFAULT 1.0",
            'patrimonio_liquido': "REAL DEFAULT 0.0",
            'plano': "TEXT DEFAULT 'Essencial'",
            'segmentos_adicionais': "INTEGER DEFAULT 0"
        }

        for coluna, tipo in novas_colunas_clientes.items():
            if coluna not in colunas_cli:
                db.execute(f"ALTER TABLE clientes ADD COLUMN {coluna} {tipo}")

        db.commit()

        # -------------------------------------------------------------
        # CNAES DOS CLIENTES
        # -------------------------------------------------------------
        db.execute('''
            CREATE TABLE IF NOT EXISTS cliente_cnaes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cliente_id INTEGER NOT NULL,
                codigo_cnae TEXT NOT NULL,
                descricao TEXT,
                tipo TEXT,
                fonte TEXT,
                consultado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (cliente_id) REFERENCES clientes(id) ON DELETE CASCADE
            )
        ''')
        db.execute('CREATE INDEX IF NOT EXISTS idx_cliente_cnaes_cliente ON cliente_cnaes(cliente_id)')
        db.execute('CREATE INDEX IF NOT EXISTS idx_cliente_cnaes_codigo ON cliente_cnaes(codigo_cnae)')

        # -------------------------------------------------------------
        # SEGMENTOS MONITORADOS DOS CLIENTES
        # -------------------------------------------------------------
        db.execute('''
            CREATE TABLE IF NOT EXISTS cliente_segmentos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cliente_id INTEGER NOT NULL,
                nome TEXT NOT NULL,
                cnaes_relacionados TEXT,
                ativo INTEGER DEFAULT 0,
                palavras_materiais TEXT,
                codigos_pdm TEXT,
                palavras_servicos TEXT,
                codigos_servico TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (cliente_id) REFERENCES clientes(id) ON DELETE CASCADE
            )
        ''')
        db.execute('CREATE INDEX IF NOT EXISTS idx_cliente_segmentos_cliente ON cliente_segmentos(cliente_id)')
        db.execute('CREATE INDEX IF NOT EXISTS idx_cliente_segmentos_ativo ON cliente_segmentos(cliente_id, ativo)')
        db.commit()

    except Exception as e:
        print(f"Erro ao garantir schema do banco: {e}")


def sincronizar_cnpj_cliente(db, cliente_id, cnpj):
    """
    Consulta o CNPJ na API e grava CNAE principal e secundários.
    Não sobrescreve palavras-chave (que agora são geradas por Segmentos via IA + Catálogo).
    """
    cnpj_limpo = normalizar_cnpj(cnpj)

    if not cnpj_limpo:
        return {
            'sucesso': False,
            'mensagem': 'CNPJ inválido. Informe os 14 dígitos do CNPJ.',
            'dados': None
        }

    try:
        dados_empresa = consultar_cnpj(cnpj_limpo)

        if not dados_empresa:
            return {
                'sucesso': False,
                'mensagem': 'Não foi possível consultar este CNPJ na API.',
                'dados': None
            }

        cnaes = dados_empresa.get('cnaes') or []

        if not cnaes:
            return {
                'sucesso': False,
                'mensagem': 'A consulta foi realizada, mas nenhum CNAE foi retornado.',
                'dados': dados_empresa
            }

        db.execute("DELETE FROM cliente_cnaes WHERE cliente_id = ?", (cliente_id,))

        quantidade_gravada = 0

        for cnae in cnaes:
            codigo = str(cnae.get('codigo') or '').strip()
            descricao = str(cnae.get('descricao') or '').strip()
            tipo = str(cnae.get('tipo') or 'Secundário').strip()

            if not codigo:
                continue

            db.execute(
                '''
                INSERT INTO cliente_cnaes (cliente_id, codigo_cnae, descricao, tipo, fonte, consultado_em)
                VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ''',
                (cliente_id, codigo, descricao, tipo, 'BrasilAPI')
            )
            quantidade_gravada += 1

        db.execute(
            '''
            UPDATE clientes
            SET cnpj = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            ''',
            (cnpj_limpo, cliente_id)
        )
        db.commit()

        return {
            'sucesso': True,
            'mensagem': f'CNPJ consultado com sucesso. {quantidade_gravada} CNAE(s) sincronizado(s).',
            'dados': dados_empresa
        }

    except Exception as e:
        db.rollback()
        print(f"Erro ao sincronizar CNPJ do cliente {cliente_id}: {e}")
        return {
            'sucesso': False,
            'mensagem': f'Erro ao sincronizar o CNPJ: {str(e)}',
            'dados': None
        }


# =========================================================================
# CLIENTES
# =========================================================================

@clientes_bp.route('/clientes')
def listar_clientes():
    try:
        db = get_db()
        garantir_schema_banco(db)

        busca = request.args.get('busca', '')

        if busca:
            termo = f'%{busca}%'
            clientes = db.execute(
                """
                SELECT * FROM clientes
                WHERE nome LIKE ? OR empresa LIKE ? OR telefone LIKE ? OR cnpj LIKE ?
                ORDER BY id DESC
                """,
                (termo, termo, termo, termo)
            ).fetchall()
        else:
            clientes = db.execute("SELECT * FROM clientes ORDER BY id DESC").fetchall()

        return render_template('leads.html', clientes=clientes, busca=busca)

    except Exception as e:
        import traceback
        erro = traceback.format_exc()
        return f"<div style='padding:20px; font-family:monospace; background:#fff3f3; color:#c00; border-radius:8px;'><h3>O Erro Real na Rota /clientes:</h3><pre style='white-space: pre-wrap;'>{erro}</pre></div>", 500


@clientes_bp.route('/clientes/novo', methods=['POST'])
def criar_cliente():
    email_usuario = session.get('usuario_email') or session.get('google_account_email')
    token_valido = False

    if email_usuario:
        email_limpo = email_usuario.replace('@', '_at_').replace('.', '_')
        token_path = os.path.join(current_app.root_path, f'token_{email_limpo}.json')
        if os.path.exists(token_path):
            token_valido = True

    if not token_valido:
        flash('É necessário conectar ao Google Drive na barra lateral para cadastrar clientes.', 'error')
        return redirect(url_for('clientes.listar_clientes'))

    nome = request.form.get('nome')
    empresa = request.form.get('empresa')
    cnpj = request.form.get('cnpj')
    porte = request.form.get('porte', 'ME')
    regime_tributario = request.form.get('regime_tributario', 'Simples Nacional')
    email = request.form.get('email')
    telefone = request.form.get('telefone')
    regioes_atuacao = request.form.get('regioes_atuacao', 'Todo o Brasil')

    if not nome:
        flash('O nome da empresa é obrigatório.', 'error')
        return redirect(url_for('clientes.listar_clientes'))

    nome_pasta_drive = sanitizar_nome(f"{nome} - {empresa}" if empresa else nome)
    drive_link = ""

    try:
        id_pasta_raiz_crm, _ = criar_pasta_drive('Palmeira Licita CRM')
        session['drive_root_folder_id'] = id_pasta_raiz_crm

        pasta_id, drive_link = criar_pasta_drive(nome_pasta_drive, pasta_pai_id=id_pasta_raiz_crm)

        for chave, nome_sub in SUBPASTAS_DRIVE.items():
            criar_pasta_drive(nome_sub, pasta_pai_id=pasta_id)

    except Exception as e:
        flash(f'Erro crítico ao integrar com o Google Drive: {str(e)}', 'error')
        return redirect(url_for('clientes.listar_clientes'))

    db = get_db()
    garantir_schema_banco(db)

    cnpj_normalizado = normalizar_cnpj(cnpj)

    cursor = db.execute(
        """
        INSERT INTO clientes (nome, empresa, cnpj, porte, regime_tributario, email, telefone, status_kanban, pasta_path)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (nome, empresa, cnpj_normalizado or cnpj, porte, regime_tributario, email, telefone, regioes_atuacao, drive_link)
    )
    cliente_id = cursor.lastrowid

    db.execute(
        "INSERT INTO historico (cliente_id, tipo, descricao) VALUES (?, ?, ?)",
        (cliente_id, 'Cadastro', f'Cliente {nome} cadastrado com pastas no Google Drive.')
    )
    db.commit()

    if cnpj_normalizado:
        resultado_cnpj = sincronizar_cnpj_cliente(db, cliente_id, cnpj_normalizado)
        if resultado_cnpj['sucesso']:
            flash('Cliente cadastrado com sucesso e integrado ao Google Drive. CNAEs sincronizados automaticamente.', 'success')
        else:
            flash(f'Cliente cadastrado, mas o CNPJ não pôde ser sincronizado: {resultado_cnpj["mensagem"]}', 'warning')
    else:
        flash('Cliente cadastrado com sucesso e integrado ao Google Drive!', 'success')

    return redirect(url_for('clientes.detalhes_cliente', cliente_id=cliente_id))


# =========================================================================
# ATUALIZAÇÃO DO CLIENTE (Com Matriz Go/No-Go e Plano)
# =========================================================================

@clientes_bp.route('/clientes/<int:cliente_id>/atualizar', methods=['POST'])
def atualizar_lead(cliente_id):

    # DADOS BÁSICOS
    nome = request.form.get('nome')
    empresa = request.form.get('empresa')
    cnpj = request.form.get('cnpj')
    porte = request.form.get('porte')
    email = request.form.get('email')
    telefone = request.form.get('telefone')
    regioes_atuacao_raw = request.form.get('regioes_atuacao')
    regioes_atuacao = regioes_atuacao_raw.strip() if regioes_atuacao_raw is not None else None
    regioes_interesse = request.form.get('regioes_interesse', '')
    palavras_chave = request.form.get('palavras_chave', '')
    palavras_chave_servicos = request.form.get('palavras_chave_servicos', '')

    # PLANO E ADICIONAIS
    plano = request.form.get('plano') or 'Essencial'
    if plano not in PLANOS_SEGMENTOS:
        plano = 'Essencial'
    monitoramento_ativo = 1 if request.form.get('monitoramento_ativo') else 0
    enviar_copia_email = 1 if request.form.get('enviar_copia_email') else 0
    emails_copia_raw = (request.form.get('emails_copia') or '').strip()
    try:
        from servicos.notificacoes import dividir_emails
        emails_copia = ', '.join(dividir_emails(emails_copia_raw))
    except Exception:
        emails_copia = emails_copia_raw

    # PARÂMETROS GO/NO-GO DO RADAR (TPO)
    regime_tributario = request.form.get('regime_tributario')
    raio_prioritario = request.form.get('raio_prioritario', '')
    raio_inviavel = request.form.get('raio_inviavel', '')

    # HIGIENIZAÇÃO DE NÚMEROS (Prevenindo quebra no SQLite)
    def parse_float_safe(valor, default=0.0):
        try:
            return float(valor)
        except (ValueError, TypeError):
            return default

    def parse_int_safe(valor, default=0):
        try:
            return int(valor)
        except (ValueError, TypeError):
            return default

    segmentos_adicionais = max(0, parse_int_safe(request.form.get('segmentos_adicionais', 0), 0))
    valor_minimo = parse_float_safe(request.form.get('valor_minimo', 0))
    valor_maximo = parse_float_safe(request.form.get('valor_maximo', 0))
    folego_caixa = parse_int_safe(request.form.get('folego_caixa', 30))
    margem_minima = parse_float_safe(request.form.get('margem_minima', 0))
    limite_garantia = parse_float_safe(request.form.get('limite_garantia', 0))
    ilc = parse_float_safe(request.form.get('ilc', 1.0))
    isg = parse_float_safe(request.form.get('isg', 1.0))
    patrimonio_liquido = parse_float_safe(request.form.get('patrimonio_liquido', 0))

    db = get_db()
    garantir_schema_banco(db)

    cliente_anterior = db.execute("SELECT * FROM clientes WHERE id = ?", (cliente_id,)).fetchone()

    if not cliente_anterior:
        flash('Cliente não encontrado.', 'error')
        return redirect(url_for('clientes.listar_clientes'))

    cnpj_anterior = normalizar_cnpj(cliente_anterior['cnpj'])
    cnpj_novo = normalizar_cnpj(cnpj)
    
    if regioes_atuacao is None:
        regioes_atuacao = cliente_anterior['status_kanban'] or ''
    if not regioes_interesse and regioes_atuacao:
        regioes_interesse = regioes_atuacao

    db.execute(
        """
        UPDATE clientes SET
            nome = ?, empresa = ?, cnpj = ?, porte = ?, regime_tributario = ?,
            email = ?, telefone = ?, status_kanban = ?, regioes_interesse = ?,
            valor_minimo = ?, valor_maximo = ?, folego_caixa = ?, margem_minima = ?,
            limite_garantia = ?, raio_prioritario = ?, raio_inviavel = ?,
            ilc = ?, isg = ?, patrimonio_liquido = ?,
            palavras_chave = ?, palavras_chave_servicos = ?,
        plano = ?, segmentos_adicionais = ?,
        monitoramento_ativo = ?, emails_copia = ?, enviar_copia_email = ?,
        updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (
            nome, empresa, cnpj_novo or cnpj, porte, regime_tributario,
            email, telefone, regioes_atuacao, regioes_interesse,
            valor_minimo, valor_maximo, folego_caixa, margem_minima,
            limite_garantia, raio_prioritario, raio_inviavel,
            ilc, isg, patrimonio_liquido,
            palavras_chave, palavras_chave_servicos,
            plano, segmentos_adicionais,
            monitoramento_ativo, emails_copia, enviar_copia_email, cliente_id
        )
    )

    db.execute(
        "INSERT INTO historico (cliente_id, tipo, descricao) VALUES (?, ?, ?)",
        (cliente_id, 'Atualização', 'Dados cadastrais e Parâmetros Go/No-Go (TPO) atualizados.')
    )
    db.commit()

    # Sincroniza CNPJ se for novo ou não houver CNAEs
    sincronizar = False
    if cnpj_novo and cnpj_novo != cnpj_anterior:
        sincronizar = True
    if cnpj_novo:
        quantidade_cnaes = db.execute("SELECT COUNT(*) FROM cliente_cnaes WHERE cliente_id = ?", (cliente_id,)).fetchone()[0]
        if quantidade_cnaes == 0:
            sincronizar = True

    if sincronizar:
        resultado_cnpj = sincronizar_cnpj_cliente(db, cliente_id, cnpj_novo)
        if resultado_cnpj['sucesso']:
            flash('Dados atualizados e CNAEs sincronizados automaticamente!', 'success')
        else:
            flash(f'Dados atualizados, porém falha no CNPJ: {resultado_cnpj["mensagem"]}', 'warning')
    else:
        flash('Dados do cliente e Matriz Go/No-Go atualizados com sucesso!', 'success')

    return redirect(url_for('clientes.detalhes_cliente', cliente_id=cliente_id))


# =========================================================================
# CONSULTA MANUAL / AJAX DO CNPJ
# =========================================================================

@clientes_bp.route('/clientes/<int:cliente_id>/cnpj/consultar', methods=['POST'])
def consultar_cnpj_cliente(cliente_id):
    db = get_db()
    garantir_schema_banco(db)

    cliente = db.execute("SELECT * FROM clientes WHERE id = ?", (cliente_id,)).fetchone()
    if not cliente:
        return jsonify({'sucesso': False, 'ok': False, 'mensagem': 'Cliente não encontrado.'}), 404

    if request.is_json:
        dados_request = request.get_json(silent=True) or {}
        cnpj = dados_request.get('cnpj')
    else:
        cnpj = request.form.get('cnpj')

    if not cnpj:
        cnpj = cliente['cnpj']

    cnpj_normalizado = normalizar_cnpj(cnpj)
    if not cnpj_normalizado:
        return jsonify({'sucesso': False, 'ok': False, 'mensagem': 'Informe um CNPJ válido com 14 dígitos.'}), 400

    resultado = sincronizar_cnpj_cliente(db, cliente_id, cnpj_normalizado)
    if not resultado['sucesso']:
        return jsonify({'sucesso': False, 'ok': False, 'mensagem': resultado['mensagem']}), 502

    dados_empresa = resultado['dados'] or {}
    cnaes = db.execute(
        """
        SELECT id, codigo_cnae, descricao, tipo, fonte, consultado_em
        FROM cliente_cnaes
        WHERE cliente_id = ?
        ORDER BY CASE WHEN tipo = 'Principal' THEN 0 ELSE 1 END, codigo_cnae
        """,
        (cliente_id,)
    ).fetchall()

    cnaes_json = [
        {
            'id': c['id'], 'codigo': c['codigo_cnae'], 'descricao': c['descricao'],
            'tipo': c['tipo'], 'fonte': c['fonte'], 'consultado_em': c['consultado_em']
        }
        for c in cnaes
    ]

    return jsonify({
        'sucesso': True,
        'ok': True,
        'cnpj': dados_empresa.get('cnpj', cnpj_normalizado),
        'fonte': 'BrasilAPI',
        'mensagem': resultado['mensagem'],
        'dados': dados_empresa,
        'empresa': {
            'razao_social': dados_empresa.get('razao_social'),
            'nome_fantasia': dados_empresa.get('nome_fantasia'),
            'cnpj': dados_empresa.get('cnpj', cnpj_normalizado),
            'uf': dados_empresa.get('uf')
        },
        'cnaes': cnaes_json
    })


# =========================================================================
# EXCLUSÃO DO CLIENTE
# =========================================================================

@clientes_bp.route('/clientes/<int:cliente_id>/deletar', methods=['POST'])
def deletar_cliente(cliente_id):
    db = get_db()
    garantir_schema_banco(db)

    cliente = db.execute("SELECT * FROM clientes WHERE id = ?", (cliente_id,)).fetchone()

    if cliente:
        db.execute("DELETE FROM cliente_segmentos WHERE cliente_id = ?", (cliente_id,))
        db.execute("DELETE FROM cliente_cnaes WHERE cliente_id = ?", (cliente_id,))
        db.execute("DELETE FROM contratos WHERE cliente_id = ?", (cliente_id,))
        db.execute("DELETE FROM historico WHERE cliente_id = ?", (cliente_id,))
        db.execute("DELETE FROM checklists WHERE cliente_id = ?", (cliente_id,))
        db.execute("DELETE FROM agenda WHERE cliente_id = ?", (cliente_id,))
        db.execute("DELETE FROM clientes WHERE id = ?", (cliente_id,))
        db.commit()
        flash(f'Cliente "{cliente["nome"]}" e seus registros vinculados foram excluídos com sucesso.', 'success')
    else:
        flash('Cliente não encontrado.', 'error')

    return redirect(url_for('clientes.listar_clientes'))


# =========================================================================
# DETALHES DO CLIENTE
# =========================================================================

@clientes_bp.route('/clientes/<int:cliente_id>')
def detalhes_cliente(cliente_id):
    db = get_db()
    garantir_schema_banco(db)

    cliente = db.execute("SELECT * FROM clientes WHERE id = ?", (cliente_id,)).fetchone()

    if not cliente:
        flash('Cliente não encontrado.', 'error')
        return redirect(url_for('clientes.listar_clientes'))

    palavras_str = cliente['palavras_chave'] if 'palavras_chave' in cliente.keys() else None
    palavras_chave = [p.strip() for p in (palavras_str or '').split(',') if p.strip()]

    plano_cliente = (cliente['plano'] if 'plano' in cliente.keys() and cliente['plano'] else 'Essencial')
    adicionais_cliente = (cliente['segmentos_adicionais'] if 'segmentos_adicionais' in cliente.keys() and cliente['segmentos_adicionais'] else 0)
    limite_segmentos = calcular_limite_segmentos(plano_cliente, adicionais_cliente)
    segmentos_cliente = carregar_segmentos_cliente(db, cliente_id)
    total_segmentos_ativos = sum(1 for s in segmentos_cliente if s['ativo'])

    cnaes_cliente = db.execute(
        """
        SELECT id, codigo_cnae, descricao, tipo, fonte, consultado_em
        FROM cliente_cnaes
        WHERE cliente_id = ?
        ORDER BY CASE WHEN tipo = 'Principal' THEN 0 ELSE 1 END, codigo_cnae
        """,
        (cliente_id,)
    ).fetchall()

    cnae_principal = None
    cnaes_secundarios = []

    for cnae in cnaes_cliente:
        if cnae['tipo'] == 'Principal' and not cnae_principal:
            cnae_principal = cnae
        else:
            cnaes_secundarios.append(cnae)

    contratos_raw = db.execute(
        """
        SELECT * FROM contratos
        WHERE cliente_id = ? AND status_contrato NOT IN ('Assinado', 'Concluído', 'Perdido')
        """,
        (cliente_id,)
    ).fetchall()

    agora = datetime.now()
    contratos_disputando = []

    for c in contratos_raw:
        c_dict = dict(c)
        if c_dict.get('data_disputa'):
            try:
                dt_disp = datetime.strptime(c_dict['data_disputa'], '%Y-%m-%dT%H:%M')
                horas_restantes = ((dt_disp - agora).total_seconds() / 3600)
                c_dict['horas_ate_disputa'] = horas_restantes
            except Exception:
                c_dict['horas_ate_disputa'] = 999
        else:
            c_dict['horas_ate_disputa'] = 999
        contratos_disputando.append(c_dict)

    contratos_assinados = db.execute(
        "SELECT * FROM contratos WHERE cliente_id = ? AND status_contrato IN ('Assinado', 'Concluído')",
        (cliente_id,)
    ).fetchall()

    contratos_perdidos = db.execute(
        "SELECT * FROM contratos WHERE cliente_id = ? AND status_contrato = 'Perdido'",
        (cliente_id,)
    ).fetchall()

    total_disputando = len(contratos_disputando)
    total_assinados = len(contratos_assinados)
    total_perdidos = len(contratos_perdidos)

    historico = db.execute(
        "SELECT * FROM historico WHERE cliente_id = ? ORDER BY data DESC",
        (cliente_id,)
    ).fetchall()

    documentos = db.execute(
        "SELECT * FROM documentos WHERE cliente_id = ? ORDER BY data_hora DESC",
        (cliente_id,)
    ).fetchall()

    fase_atual = 'Fase 01 - Prospecção'
    itens_checklist = CHECKLISTS_FASES.get(fase_atual, [])

    checks_db = db.execute(
        "SELECT item, concluido, data_vencimento, data_upload FROM checklists WHERE cliente_id = ?",
        (cliente_id,)
    ).fetchall()

    checklist_status = {
        row['item']: {
            'concluido': row['concluido'],
            'vencimento': row['data_vencimento'],
            'data_upload': row['data_upload']
        }
        for row in checks_db
    }
    
    novidades_cliente_nao_lidas = 0
    try:
        row_nov = db.execute(
            "SELECT COUNT(*) FROM monitoramento_alertas WHERE cliente_id = ? AND status = 'nao_lida'",
            (cliente_id,),
        ).fetchone()
        novidades_cliente_nao_lidas = int(row_nov[0] or 0) if row_nov else 0
    except Exception:
        novidades_cliente_nao_lidas = 0

    return render_template(
        'lead_detalhe.html',
        novidades_cliente_nao_lidas=novidades_cliente_nao_lidas,
        cliente=cliente,
        palavras_chave=palavras_chave,
        plano_cliente=plano_cliente,
        adicionais_cliente=adicionais_cliente,
        limite_segmentos=limite_segmentos,
        segmentos_cliente=segmentos_cliente,
        total_segmentos_ativos=total_segmentos_ativos,
        cnaes_cliente=cnaes_cliente,
        cnae_principal=cnae_principal,
        cnaes_secundarios=cnaes_secundarios,
        contratos_disputando=contratos_disputando,
        contratos_assinados=contratos_assinados,
        contratos_perdidos=contratos_perdidos,
        total_disputando=total_disputando,
        total_assinados=total_assinados,
        total_perdidos=total_perdidos,
        historico=historico,
        documentos=documentos,
        fases_licita=list(CHECKLISTS_FASES.keys()),
        itens_checklist=itens_checklist,
        checklist_status=checklist_status
    )


# =========================================================================
# ATUALIZAÇÃO MANUAL DOS DADOS DO CNPJ / RADAR
# =========================================================================

@clientes_bp.route('/clientes/<int:cliente_id>/radar/atualizar-cnpj', methods=['POST'])
def atualizar_radar_cnpj(cliente_id):
    db = get_db()
    garantir_schema_banco(db)

    cliente = db.execute("SELECT * FROM clientes WHERE id = ?", (cliente_id,)).fetchone()

    if not cliente:
        flash('Cliente não encontrado.', 'error')
        return redirect(url_for('clientes.listar_clientes'))

    if not cliente['cnpj']:
        flash('Este cliente não possui um CNPJ cadastrado.', 'error')
        return redirect(url_for('clientes.detalhes_cliente', cliente_id=cliente_id))

    resultado = sincronizar_cnpj_cliente(db, cliente_id, cliente['cnpj'])

    if resultado['sucesso']:
        flash('CNAEs atualizados automaticamente pelo CNPJ com sucesso!', 'success')
    else:
        flash(resultado['mensagem'], 'warning')

    return redirect(url_for('clientes.detalhes_cliente', cliente_id=cliente_id))


# =========================================================================
# GERAÇÃO DE SEGMENTOS E TERMOS VIA IA (GEMINI + CATMAT/CATSERV LOCAL)
# =========================================================================

@clientes_bp.route('/clientes/<int:cliente_id>/gerar-termos-ia', methods=['POST'])
def gerar_termos_ia(cliente_id):
    db = get_db()
    garantir_schema_banco(db)

    cliente = db.execute("SELECT * FROM clientes WHERE id = ?", (cliente_id,)).fetchone()
    if not cliente:
        return jsonify({'sucesso': False, 'mensagem': 'Cliente não encontrado.'}), 404

    cnaes = db.execute(
        """
        SELECT codigo_cnae, descricao, tipo
        FROM cliente_cnaes
        WHERE cliente_id = ?
        ORDER BY CASE WHEN tipo = 'Principal' THEN 0 ELSE 1 END, codigo_cnae
        """,
        (cliente_id,)
    ).fetchall()

    if not cnaes:
        return jsonify({'sucesso': False, 'mensagem': 'O cliente não possui CNAEs cadastrados. Consulte o CNPJ primeiro.'}), 400

    cnaes_lista = [dict(c) for c in cnaes]

    # Se o consultor marcou CNAEs específicos na tela, analisa SOMENTE os marcados
    payload = request.get_json(silent=True) or {}
    cnaes_selecionados = payload.get('cnaes_selecionados') or []
    if cnaes_selecionados:
        selecionados_set = {str(c).strip() for c in cnaes_selecionados if str(c).strip()}
        filtrados = [c for c in cnaes_lista if str(c.get('codigo_cnae') or '').strip() in selecionados_set]
        if filtrados:
            cnaes_lista = filtrados

    try:
        resultado = gerar_segmentos_e_termos_ia(cnaes_lista)
        segmentos_gerados = resultado.get('segmentos') or []
        if not segmentos_gerados:
            return jsonify({'sucesso': False, 'mensagem': 'A IA não retornou segmentos. Tente novamente.'}), 500

        plano = cliente['plano'] if 'plano' in cliente.keys() and cliente['plano'] else 'Essencial'
        adicionais = cliente['segmentos_adicionais'] if 'segmentos_adicionais' in cliente.keys() and cliente['segmentos_adicionais'] else 0
        limite = calcular_limite_segmentos(plano, adicionais)

        db.execute("DELETE FROM cliente_segmentos WHERE cliente_id = ?", (cliente_id,))

        for idx, seg in enumerate(segmentos_gerados):
            ativo = 1 if idx < limite else 0
            db.execute(
                """
                INSERT INTO cliente_segmentos (
                    cliente_id, nome, cnaes_relacionados, ativo,
                    palavras_materiais, codigos_pdm,
                    palavras_servicos, codigos_servico
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cliente_id,
                    seg.get('nome') or f'Segmento {idx + 1}',
                    json.dumps(seg.get('cnaes') or [], ensure_ascii=False),
                    ativo,
                    seg.get('palavras_materiais') or '',
                    json.dumps(seg.get('codigos_pdm') or [], ensure_ascii=False),
                    seg.get('palavras_servicos') or '',
                    json.dumps(seg.get('codigos_servico') or [], ensure_ascii=False),
                )
            )

        mat_str, serv_str = sincronizar_palavras_cliente_dos_segmentos(db, cliente_id)
        db.commit()

        segmentos_salvos = carregar_segmentos_cliente(db, cliente_id)

        return jsonify({
            'sucesso': True,
            'segmentos': segmentos_salvos,
            'materiais': mat_str,
            'servicos': serv_str,
            'limite_segmentos': limite,
            'catalogo_validado': resultado.get('catalogo_validado', False),
            'mensagem': f'{len(segmentos_salvos)} segmento(s) gerado(s) e validado(s) no catálogo oficial.'
        })
    except Exception as e:
        db.rollback()
        return jsonify({'sucesso': False, 'mensagem': f'Erro na IA: {str(e)}'}), 500


# =========================================================================
# SALVAR SEGMENTOS, PLANO E ADICIONAIS DO CLIENTE (AJAX)
# =========================================================================

@clientes_bp.route('/clientes/<int:cliente_id>/segmentos/salvar', methods=['POST'])
def salvar_segmentos_cliente(cliente_id):
    db = get_db()
    garantir_schema_banco(db)

    cliente = db.execute("SELECT id FROM clientes WHERE id = ?", (cliente_id,)).fetchone()
    if not cliente:
        return jsonify({'sucesso': False, 'mensagem': 'Cliente não encontrado.'}), 404

    payload = request.get_json(silent=True) or {}
    plano = payload.get('plano') or 'Essencial'
    if plano not in PLANOS_SEGMENTOS:
        plano = 'Essencial'

    try:
        adicionais = max(0, int(payload.get('segmentos_adicionais') or 0))
    except (TypeError, ValueError):
        adicionais = 0

    limite = calcular_limite_segmentos(plano, adicionais)
    segmentos = payload.get('segmentos') or []

    ativos = sum(1 for s in segmentos if s.get('ativo'))
    if ativos > limite:
        return jsonify({
            'sucesso': False,
            'mensagem': f'O plano {plano} (+{adicionais} adicional) permite até {limite} segmento(s) monitorado(s), mas {ativos} foram selecionados.'
        }), 400

    try:
        db.execute(
            "UPDATE clientes SET plano = ?, segmentos_adicionais = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (plano, adicionais, cliente_id)
        )
        db.execute("DELETE FROM cliente_segmentos WHERE cliente_id = ?", (cliente_id,))

        for idx, seg in enumerate(segmentos):
            nome = str(seg.get('nome') or f'Segmento {idx + 1}').strip()
            if not nome:
                continue
            db.execute(
                """
                INSERT INTO cliente_segmentos (
                    cliente_id, nome, cnaes_relacionados, ativo,
                    palavras_materiais, codigos_pdm,
                    palavras_servicos, codigos_servico
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cliente_id,
                    nome,
                    json.dumps(seg.get('cnaes') or [], ensure_ascii=False),
                    1 if seg.get('ativo') else 0,
                    str(seg.get('palavras_materiais') or '').strip(),
                    json.dumps(seg.get('codigos_pdm') or [], ensure_ascii=False),
                    str(seg.get('palavras_servicos') or '').strip(),
                    json.dumps(seg.get('codigos_servico') or [], ensure_ascii=False),
                )
            )

        mat_str, serv_str = sincronizar_palavras_cliente_dos_segmentos(db, cliente_id)
        db.commit()

        return jsonify({
            'sucesso': True,
            'plano': plano,
            'segmentos_adicionais': adicionais,
            'limite_segmentos': limite,
            'materiais': mat_str,
            'servicos': serv_str,
            'segmentos': carregar_segmentos_cliente(db, cliente_id),
            'mensagem': 'Plano e segmentos salvos com sucesso!'
        })
    except Exception as e:
        db.rollback()
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao salvar segmentos: {str(e)}'}), 500




# =========================================================================
# ATUALIZAÇÃO REGIOES
# =========================================================================
@clientes_bp.route('/clientes/<int:cliente_id>/regioes/salvar', methods=['POST'])
def salvar_regioes_cliente(cliente_id):
    db = get_db()
    garantir_schema_banco(db)

    cliente = db.execute("SELECT * FROM clientes WHERE id = ?", (cliente_id,)).fetchone()
    if not cliente:
        return jsonify({'sucesso': False, 'mensagem': 'Cliente não encontrado.'}), 404

    payload = request.get_json(silent=True) or {}
    regioes_atuacao = str(payload.get('regioes_atuacao') or '').strip()

    try:
        db.execute(
            """
            UPDATE clientes
            SET status_kanban = ?, regioes_interesse = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (regioes_atuacao, regioes_atuacao, cliente_id)
        )
        db.execute(
            "INSERT INTO historico (cliente_id, tipo, descricao) VALUES (?, ?, ?)",
            (cliente_id, 'Atualização', f'Regiões de atuação atualizadas: {regioes_atuacao or "Nenhuma selecionada"}.')
        )
        db.commit()
        return jsonify({
            'sucesso': True,
            'regioes_atuacao': regioes_atuacao,
            'mensagem': 'Regiões de atuação salvas com sucesso!'
        })
    except Exception as e:
        db.rollback()
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao salvar regiões: {str(e)}'}), 500
        
# =========================================================================
# ATUALIZAÇÃO MANUAL DOS TERMOS DO RADAR
# =========================================================================

@clientes_bp.route('/clientes/<int:cliente_id>/radar/atualizar', methods=['POST'])
def atualizar_radar_cliente(cliente_id):
    db = get_db()
    garantir_schema_banco(db)

    novas_palavras = request.form.get('palavras_chave', '')
    novas_palavras_servicos = request.form.get('palavras_chave_servicos', '')

    db.execute(
        "UPDATE clientes SET palavras_chave = ?, palavras_chave_servicos = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (novas_palavras, novas_palavras_servicos, cliente_id)
    )
    db.commit()

    flash('Termos do Radar PNCP salvos/atualizados com sucesso!', 'success')
    return redirect(url_for('clientes.detalhes_cliente', cliente_id=cliente_id))


# =========================================================================
# NOVA LICITAÇÃO / CONTRATO
# =========================================================================

@clientes_bp.route('/clientes/<int:cliente_id>/contrato/novo', methods=['POST'])
def adicionar_contrato(cliente_id):
    numero_pregao = request.form.get('numero_pregao')
    objeto = request.form.get('objeto')
    valor = parse_valor(request.form.get('valor'))

    orgao_entidade = request.form.get('orgao_entidade')
    unidade_compradora = request.form.get('unidade_compradora')
    localidade = request.form.get('localidade')
    modalidade = request.form.get('modalidade')
    amparo_legal = request.form.get('amparo_legal')
    modo_disputa = request.form.get('modo_disputa')
    registro_preco = request.form.get('registro_preco')
    fonte_orcamentaria = request.form.get('fonte_orcamentaria')
    fonte = request.form.get('fonte')
    link_portal = request.form.get('link_portal')
    proposta_pncp = request.form.get('proposta_pncp')

    data_divulgacao = request.form.get('data_divulgacao')
    data_inicio = request.form.get('data_inicio')
    prazo_fatal = request.form.get('prazo_fatal')
    data_disputa = request.form.get('data_disputa')

    db = get_db()
    garantir_schema_banco(db)

    cliente = db.execute("SELECT * FROM clientes WHERE id = ?", (cliente_id,)).fetchone()

    try:
        id_pasta_raiz_crm = session.get('drive_root_folder_id')
        if not id_pasta_raiz_crm:
            id_pasta_raiz_crm, _ = criar_pasta_drive('Palmeira Licita CRM')
            session['drive_root_folder_id'] = id_pasta_raiz_crm

        nome_pasta_cliente = sanitizar_nome(f"{cliente['nome']} - {cliente['empresa']}" if cliente['empresa'] else cliente['nome'])
        pasta_cliente_id, _ = criar_pasta_drive(nome_pasta_cliente, pasta_pai_id=id_pasta_raiz_crm)
        pasta_lic_id, _ = criar_pasta_drive('07 - LICITAÇÕES', pasta_pai_id=pasta_cliente_id)

        nome_orgao = f" - {orgao_entidade}" if orgao_entidade else ""
        nome_pasta_pregao = sanitizar_nome(f"Pregão {numero_pregao}{nome_orgao}")
        pasta_pregao_id, _ = criar_pasta_drive(nome_pasta_pregao, pasta_pai_id=pasta_lic_id)

        arquivos_edital = request.files.getlist('arquivo_edital')
        for arq in arquivos_edital:
            if arq and arq.filename:
                fazer_upload_arquivo_drive(arq, arq.filename, pasta_pregao_id)
    except Exception as e:
        flash(f'Atenção: A licitação foi salva no sistema, mas houve um erro no Google Drive: {str(e)}', 'warning')

    db.execute(
        '''
        INSERT INTO contratos (
            cliente_id, numero_pregao, objeto, valor, status_contrato, prazo_fatal, orgao_entidade,
            unidade_compradora, localidade, modalidade, amparo_legal, modo_disputa, registro_preco,
            fonte_orcamentaria, data_divulgacao, data_inicio, fonte, link_portal, proposta_pncp, data_disputa
        )
        VALUES (
            ?, ?, ?, ?, 'Fase 01 - Prospecção', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
        )
        ''',
        (
            cliente_id, numero_pregao, objeto, valor, prazo_fatal, orgao_entidade, unidade_compradora,
            localidade, modalidade, amparo_legal, modo_disputa, registro_preco, fonte_orcamentaria,
            data_divulgacao, data_inicio, fonte, link_portal, proposta_pncp, data_disputa
        )
    )

    if data_disputa:
        data_disp_clean = data_disputa.split('T')[0] if 'T' in data_disputa else data_disputa
        db.execute(
            "INSERT INTO agenda (cliente_id, titulo, descricao, data_vencimento, prioridade, status) VALUES (?, ?, ?, ?, 'Alta', 'Pendente')",
            (cliente_id, f"⚡ SESSÃO PÚBLICA / DISPUTA: {numero_pregao}", f"Sessão de Lances para {cliente['nome']}. Órgão: {orgao_entidade}", data_disp_clean)
        )

    if data_inicio:
        data_ini_clean = data_inicio.split('T')[0] if 'T' in data_inicio else data_inicio
        db.execute(
            "INSERT INTO agenda (cliente_id, titulo, descricao, data_vencimento, prioridade, status) VALUES (?, ?, ?, ?, 'Média', 'Pendente')",
            (cliente_id, f"🟢 Abertura (Início de Propostas): {numero_pregao}", f"Cliente: {cliente['nome']}. Órgão: {orgao_entidade}", data_ini_clean)
        )

    if prazo_fatal:
        data_fim_clean = prazo_fatal.split('T')[0] if 'T' in prazo_fatal else prazo_fatal
        db.execute(
            "INSERT INTO agenda (cliente_id, titulo, descricao, data_vencimento, prioridade, status) VALUES (?, ?, ?, ?, 'Alta', 'Pendente')",
            (cliente_id, f"🔴 Fim de Propostas (Prazo Fatal): {numero_pregao}", f"Atenção ao envio. Objeto: {objeto}", data_fim_clean)
        )

    db.execute(
        "INSERT INTO historico (cliente_id, tipo, descricao) VALUES (?, ?, ?)",
        (cliente_id, 'Licitação', f'Cadastrada nova licitação: Pregão nº {numero_pregao}.')
    )
    db.commit()

    flash('Nova licitação e prazos da agenda adicionados com sucesso!', 'success')
    return redirect(url_for('clientes.detalhes_cliente', cliente_id=cliente_id))


# =========================================================================
# ATUALIZAR STATUS DO CONTRATO
# =========================================================================

@clientes_bp.route('/contrato/<int:contrato_id>/atualizar-status', methods=['POST'])
def atualizar_status_contrato(contrato_id):
    novo_status = request.form.get('status_contrato')
    db = get_db()
    garantir_schema_banco(db)

    contrato = db.execute("SELECT * FROM contratos WHERE id = ?", (contrato_id,)).fetchone()

    if not contrato:
        flash('Contrato não encontrado.', 'error')
        return redirect(url_for('clientes.listar_clientes'))

    cliente_id = contrato['cliente_id']

    db.execute("UPDATE contratos SET status_contrato = ? WHERE id = ?", (novo_status, contrato_id))
    db.execute(
        "INSERT INTO historico (cliente_id, tipo, descricao) VALUES (?, ?, ?)",
        (cliente_id, 'Contrato', f'Pregão {contrato["numero_pregao"]} movido para: {novo_status}.')
    )
    db.commit()

    flash(f'Licitação atualizada para: {novo_status} com sucesso!', 'success')
    return redirect(url_for('clientes.detalhes_cliente', cliente_id=cliente_id))


# =========================================================================
# EDITAR CONTRATO
# =========================================================================

@clientes_bp.route('/contrato/<int:contrato_id>/editar', methods=['POST'])
def editar_contrato(contrato_id):
    numero_pregao = request.form.get('numero_pregao')
    objeto = request.form.get('objeto')
    valor = parse_valor(request.form.get('valor'))
    orgao_entidade = request.form.get('orgao_entidade')
    unidade_compradora = request.form.get('unidade_compradora')
    localidade = request.form.get('localidade')
    modalidade = request.form.get('modalidade')
    amparo_legal = request.form.get('amparo_legal')
    modo_disputa = request.form.get('modo_disputa')
    registro_preco = request.form.get('registro_preco')
    fonte_orcamentaria = request.form.get('fonte_orcamentaria')
    fonte = request.form.get('fonte')
    link_portal = request.form.get('link_portal')
    proposta_pncp = request.form.get('proposta_pncp')
    data_divulgacao = request.form.get('data_divulgacao')
    data_inicio = request.form.get('data_inicio')
    prazo_fatal = request.form.get('prazo_fatal')
    data_disputa = request.form.get('data_disputa')

    db = get_db()
    garantir_schema_banco(db)

    contrato = db.execute("SELECT * FROM contratos WHERE id = ?", (contrato_id,)).fetchone()

    if not contrato:
        flash('Contrato não encontrado.', 'error')
        return redirect(url_for('clientes.listar_clientes'))

    cliente_id = contrato['cliente_id']
    cliente = db.execute("SELECT * FROM clientes WHERE id = ?", (cliente_id,)).fetchone()

    try:
        id_pasta_raiz_crm = session.get('drive_root_folder_id')
        if not id_pasta_raiz_crm:
            id_pasta_raiz_crm, _ = criar_pasta_drive('Palmeira Licita CRM')
            session['drive_root_folder_id'] = id_pasta_raiz_crm

        nome_pasta_cliente = sanitizar_nome(f"{cliente['nome']} - {cliente['empresa']}" if cliente['empresa'] else cliente['nome'])
        pasta_cliente_id, _ = criar_pasta_drive(nome_pasta_cliente, pasta_pai_id=id_pasta_raiz_crm)
        pasta_lic_id, _ = criar_pasta_drive('07 - LICITAÇÕES', pasta_pai_id=pasta_cliente_id)

        nome_orgao = f" - {orgao_entidade}" if orgao_entidade else ""
        nome_pasta_pregao = sanitizar_nome(f"Pregão {numero_pregao}{nome_orgao}")
        pasta_pregao_id, _ = criar_pasta_drive(nome_pasta_pregao, pasta_pai_id=pasta_lic_id)

        arquivos_edital = request.files.getlist('arquivo_edital')
        for arq in arquivos_edital:
            if arq and arq.filename:
                fazer_upload_arquivo_drive(arq, arq.filename, pasta_pregao_id)
    except Exception as e:
        flash(f'Atenção: A licitação foi atualizada, mas houve um erro no Google Drive: {str(e)}', 'warning')

    db.execute(
        """
        UPDATE contratos SET
            numero_pregao = ?, objeto = ?, valor = ?, prazo_fatal = ?, orgao_entidade = ?,
            unidade_compradora = ?, localidade = ?, modalidade = ?, amparo_legal = ?,
            modo_disputa = ?, registro_preco = ?, fonte_orcamentaria = ?, data_divulgacao = ?,
            data_inicio = ?, fonte = ?, link_portal = ?, proposta_pncp = ?, data_disputa = ?
        WHERE id = ?
        """,
        (
            numero_pregao, objeto, valor, prazo_fatal, orgao_entidade, unidade_compradora,
            localidade, modalidade, amparo_legal, modo_disputa, registro_preco,
            fonte_orcamentaria, data_divulgacao, data_inicio, fonte, link_portal,
            proposta_pncp, data_disputa, contrato_id
        )
    )

    if data_disputa:
        data_disp_clean = data_disputa.split('T')[0] if 'T' in data_disputa else data_disputa
        db.execute(
            "DELETE FROM agenda WHERE cliente_id = ? AND titulo LIKE ?",
            (cliente_id, f"%SESSÃO PÚBLICA / DISPUTA: {numero_pregao}%")
        )
        db.execute(
            "INSERT INTO agenda (cliente_id, titulo, descricao, data_vencimento, prioridade, status) VALUES (?, ?, ?, ?, 'Alta', 'Pendente')",
            (cliente_id, f"⚡ SESSÃO PÚBLICA / DISPUTA: {numero_pregao}", f"Sessão de Lances. Órgão: {orgao_entidade}", data_disp_clean)
        )

    db.execute(
        "INSERT INTO historico (cliente_id, tipo, descricao) VALUES (?, ?, ?)",
        (cliente_id, 'Edição', f'Dados do Pregão {numero_pregao} atualizados.')
    )
    db.commit()

    flash('Licitação atualizada com sucesso!', 'success')
    return redirect(url_for('clientes.detalhes_cliente', cliente_id=cliente_id))


# =========================================================================
# SALVAR CHECKLIST
# =========================================================================

@clientes_bp.route('/clientes/<int:cliente_id>/checklist/salvar', methods=['POST'])
def salvar_checklist(cliente_id):
    db = get_db()
    garantir_schema_banco(db)

    cliente = db.execute("SELECT * FROM clientes WHERE id = ?", (cliente_id,)).fetchone()
    todos_os_itens = list(MAPA_PASTAS_CHECKLIST.keys())
    hoje_str = datetime.now().strftime('%Y-%m-%d')

    for item in todos_os_itens:
        concluido = 1 if request.form.get(f'check_{item}') else 0
        data_vencimento = request.form.get(f'venc_{item}') or None
        data_upload_manual = request.form.get(f'lastup_{item}') or None
        arquivo_key = f'file_{item}'
        arquivos = request.files.getlist(arquivo_key)
        houve_upload = any(arq and arq.filename for arq in arquivos)
        data_upload_final = hoje_str if houve_upload else data_upload_manual

        existente = db.execute(
            "SELECT id FROM checklists WHERE cliente_id = ? AND item = ?", (cliente_id, item)
        ).fetchone()

        if existente:
            db.execute(
                "UPDATE checklists SET concluido = ?, data_vencimento = ?, data_upload = ? WHERE cliente_id = ? AND item = ?",
                (concluido, data_vencimento, data_upload_final, cliente_id, item)
            )
        else:
            db.execute(
                "INSERT INTO checklists (cliente_id, fase, item, concluido, data_vencimento, data_upload) VALUES (?, 'Geral', ?, ?, ?, ?)",
                (cliente_id, item, concluido, data_vencimento, data_upload_final)
            )

        for arq in arquivos:
            if arq and arq.filename:
                try:
                    id_pasta_raiz_crm = session.get('drive_root_folder_id')
                    if not id_pasta_raiz_crm:
                        id_pasta_raiz_crm, _ = criar_pasta_drive('Palmeira Licita CRM')
                        session['drive_root_folder_id'] = id_pasta_raiz_crm

                    nome_pasta_cliente = sanitizar_nome(f"{cliente['nome']} - {cliente['empresa']}" if cliente['empresa'] else cliente['nome'])
                    pasta_cliente_id, _ = criar_pasta_drive(nome_pasta_cliente, pasta_pai_id=id_pasta_raiz_crm)
                    nome_pasta_destino = MAPA_PASTAS_CHECKLIST.get(item, '01 - HABILITAÇÃO JURÍDICA')
                    pasta_destino_id, _ = criar_pasta_drive(nome_pasta_destino, pasta_pai_id=pasta_cliente_id)
                    fazer_upload_arquivo_drive(arq, arq.filename, pasta_destino_id)
                except Exception as e:
                    flash(f'Erro no upload do documento {item}: {str(e)}', 'warning')

        if data_vencimento:
            try:
                data_venc_dt = datetime.strptime(data_vencimento, '%Y-%m-%d')
                data_alerta = data_venc_dt - timedelta(days=15)
                titulo_agenda = f"⚠️ VENCIMENTO PRÓXIMO: {item[:20]}... - {cliente['nome']}"

                db.execute(
                    "DELETE FROM agenda WHERE cliente_id = ? AND titulo LIKE ?",
                    (cliente_id, f"%{item[:20]}%")
                )
                db.execute(
                    "INSERT INTO agenda (cliente_id, titulo, descricao, data_vencimento, prioridade, status) VALUES (?, ?, ?, ?, 'Alta', 'Pendente')",
                    (cliente_id, titulo_agenda, f"O documento vence em {data_venc_dt.strftime('%d/%m/%Y')}.", data_alerta.strftime('%Y-%m-%d'))
                )
            except Exception:
                pass

    db.commit()
    flash('Checklist e informações salvas com sucesso!', 'success')
    return redirect(url_for('clientes.detalhes_cliente', cliente_id=cliente_id))


# =========================================================================
# HISTÓRICO
# =========================================================================

@clientes_bp.route('/clientes/<int:cliente_id>/historico/novo', methods=['POST'])
def adicionar_historico(cliente_id):
    tipo = request.form.get('tipo', 'Anotação')
    descricao = request.form.get('descricao')

    if descricao:
        db = get_db()
        garantir_schema_banco(db)
        db.execute(
            "INSERT INTO historico (cliente_id, tipo, descricao) VALUES (?, ?, ?)",
            (cliente_id, tipo, descricao)
        )
        db.commit()
        flash('Histórico registrado com sucesso.', 'success')

    return redirect(url_for('clientes.detalhes_cliente', cliente_id=cliente_id))


# =========================================================================
# EXPORTAÇÃO
# =========================================================================

@clientes_bp.route('/clientes/exportar')
def exportar_clientes():
    db = get_db()
    garantir_schema_banco(db)

    clientes = db.execute("SELECT * FROM clientes").fetchall()
    contratos = db.execute("SELECT * FROM contratos").fetchall()
    cnaes = db.execute("SELECT * FROM cliente_cnaes").fetchall()
    segmentos = db.execute("SELECT * FROM cliente_segmentos").fetchall()

    dados_exportacao = {
        "clientes": [dict(c) for c in clientes],
        "contratos": [dict(ct) for ct in contratos],
        "cliente_cnaes": [dict(cnae) for cnae in cnaes],
        "cliente_segmentos": [dict(seg) for seg in segmentos],
        "versao_crm": "1.2",
        "data_exportacao": datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    }

    json_data = json.dumps(dados_exportacao, ensure_ascii=False, indent=4)

    return Response(
        json_data,
        mimetype="application/json",
        headers={"Content-Disposition": "attachment;filename=backup_clientes_palmeira_licita.json"}
    )


# =========================================================================
# IMPORTAÇÃO
# =========================================================================

@clientes_bp.route('/clientes/importar', methods=['POST'])
def importar_clientes():
    arquivo = request.files.get('arquivo_json')

    if not arquivo or not arquivo.filename.endswith('.json'):
        flash('Por favor, envie um arquivo .json válido para importação.', 'error')
        return redirect(url_for('clientes.listar_clientes'))

    try:
        conteudo = arquivo.read().decode('utf-8')
        dados = json.loads(conteudo)

        db = get_db()
        garantir_schema_banco(db)
        importados = 0

        for c in dados.get('clientes', []):
            cnpj = c.get('cnpj')
            existente = None

            if cnpj:
                cnpj_normalizado = normalizar_cnpj(cnpj)
                existente = db.execute("SELECT id FROM clientes WHERE cnpj = ?", (cnpj_normalizado or cnpj,)).fetchone()

            if not existente:
                cursor = db.execute(
                    """
                    INSERT INTO clientes (nome, empresa, cnpj, porte, regime_tributario, email, telefone, status_kanban, pasta_path)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        c.get('nome'), c.get('empresa'), normalizar_cnpj(c.get('cnpj')) or c.get('cnpj'),
                        c.get('porte', 'ME'), c.get('regime_tributario'), c.get('email'), c.get('telefone'),
                        c.get('status_kanban'), c.get('pasta_path')
                    )
                )
                cliente_id_importado = cursor.lastrowid
                importados += 1

                cnaes_importados = c.get('cnaes', [])
                for cnae in cnaes_importados:
                    codigo = str(cnae.get('codigo') or cnae.get('codigo_cnae') or '').strip()
                    if not codigo:
                        continue

                    db.execute(
                        "INSERT INTO cliente_cnaes (cliente_id, codigo_cnae, descricao, tipo, fonte) VALUES (?, ?, ?, ?, ?)",
                        (cliente_id_importado, codigo, cnae.get('descricao', ''), cnae.get('tipo', 'Secundário'), cnae.get('fonte', 'Importação'))
                    )

        db.commit()
        flash(f'Importação concluída com sucesso! {importados} novos registros integrados.', 'success')

    except Exception as e:
        flash(f'Erro ao processar o arquivo de importação: {str(e)}', 'error')

    return redirect(url_for('clientes.listar_clientes'))