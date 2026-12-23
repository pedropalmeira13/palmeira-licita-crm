import os
import sqlite3
from flask import g, current_app


def get_db():
    if 'db' not in g:
        # Aponta DIRETAMENTE para o seu banco original (database.db)
        db_dir = os.path.join(current_app.root_path, 'instance')
        os.makedirs(db_dir, exist_ok=True)
        db_path = os.path.join(db_dir, 'database.db')

        db = sqlite3.connect(db_path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=30000")

        # Garante a criação das tabelas diretamente na conexão
        criar_tabelas_usuario_conexao(db)

        g.db = db

    return g.db


def get_auth_db():
    """Banco central para gerenciar o cadastro e login de usuários locais."""
    auth_dir = os.path.join(current_app.root_path, 'instance')
    os.makedirs(auth_dir, exist_ok=True)
    auth_path = os.path.join(auth_dir, 'auth.db')
    conn = sqlite3.connect(auth_path)
    conn.row_factory = sqlite3.Row
    return conn


def get_radar_db():
    """Banco centralizado e isolado para armazenar dados brutos do Radar."""
    if 'radar_db' not in g:
        radar_dir = os.path.join(current_app.root_path, 'instance')
        os.makedirs(radar_dir, exist_ok=True)
        radar_path = os.path.join(radar_dir, 'radar.db')

        conn = sqlite3.connect(radar_path)
        conn.row_factory = sqlite3.Row
        g.radar_db = conn
    return g.radar_db


def close_db(e=None):
    db = g.pop('db', None)
    if db is not None:
        db.close()

    radar_db = g.pop('radar_db', None)
    if radar_db is not None:
        radar_db.close()


def init_db(app):
    app.teardown_appcontext(close_db)
    with app.app_context():
        # Inicializa a tabela central de usuários no auth.db
        conn = get_auth_db()
        conn.execute('''
            CREATE TABLE IF NOT EXISTS usuarios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nome TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                senha TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        conn.commit()
        conn.close()

        # Inicializa as tabelas do Radar de Licitações Públicas (radar.db)
        radar_path = os.path.join(app.root_path, 'instance', 'radar.db')
        radar_conn = sqlite3.connect(radar_path)

        # Tabela 1: Oportunidades Abertas (Captação Diária)
        radar_conn.execute('''
            CREATE TABLE IF NOT EXISTS licitacao_radar (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                id_api_governo TEXT UNIQUE,
                orgao TEXT,
                uasg TEXT,
                estado TEXT,
                cidade TEXT,
                objeto TEXT,
                modalidade TEXT,
                data_publicacao DATETIME,
                data_disputa DATETIME,
                valor_estimado REAL,
                link_pncp TEXT,
                status_farol TEXT DEFAULT 'Pendente',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Tabela 2: Catálogo de Itens do Governo (Catmat/Catserv) para IA
        radar_conn.execute('''
            CREATE TABLE IF NOT EXISTS catmat_catserv (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                codigo TEXT NOT NULL,
                descricao TEXT NOT NULL,
                tipo TEXT NOT NULL
            )
        ''')

        # Tabela 3: Histórico de Mercado (Licitações Encerradas/Homologadas)
        radar_conn.execute('''
            CREATE TABLE IF NOT EXISTS mercado_historico (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                id_api_governo TEXT UNIQUE,
                orgao TEXT,
                objeto TEXT,
                valor_homologado REAL,
                cnpj_vencedor TEXT,
                empresa_vencedora TEXT,
                data_homologacao DATETIME,
                uf TEXT
            )
        ''')

        # Tabela 4: Contratos Vigentes (Alerta de Vencimentos)
        radar_conn.execute('''
            CREATE TABLE IF NOT EXISTS contratos_vigentes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                id_contrato_pncp TEXT UNIQUE,
                orgao TEXT,
                objeto TEXT,
                valor_contrato REAL,
                cnpj_fornecedor TEXT,
                empresa_fornecedora TEXT,
                data_inicio DATE,
                data_fim DATE,
                link_pncp TEXT
            )
        ''')

        radar_conn.commit()
        radar_conn.close()

        # Garante a conexão e manutenção do banco principal
        main_db = get_db()
        main_db.commit()


def criar_tabelas_usuario_conexao(db_conn):
    """Executa a criação de todas as tabelas e colunas no banco do CRM."""

    # 1. Tabela de Clientes / Leads
    db_conn.execute('''
        CREATE TABLE IF NOT EXISTS clientes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nome TEXT NOT NULL,
            empresa TEXT,
            cnpj TEXT,
            porte TEXT DEFAULT 'ME',
            regime_tributario TEXT,
            email TEXT,
            telefone TEXT,
            cep TEXT,
            endereco TEXT,
            cidade TEXT,
            uf TEXT,
            status_kanban TEXT DEFAULT 'Fase 01 - Prospecção',
            pasta_path TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # Garante colunas adicionais em clientes sem falhar se alguma já existir
    colunas_clientes = {
        col[1] for col in db_conn.execute("PRAGMA table_info(clientes)").fetchall()
    }
    colunas_extras_clientes = {
        'cnaes_interesse': 'TEXT',
        'regioes_interesse': 'TEXT',
        'valor_minimo': 'REAL DEFAULT 0',
        'valor_maximo': 'REAL DEFAULT 0',
        'palavras_chave': 'TEXT',
        'palavras_chave_servicos': 'TEXT',
        'plano': "TEXT DEFAULT 'Essencial'",
        'segmentos_adicionais': 'INTEGER DEFAULT 0',
        'monitoramento_ativo': 'INTEGER DEFAULT 1',
        'emails_copia': 'TEXT',
        'enviar_copia_email': 'INTEGER DEFAULT 0',
        'ultimo_monitoramento_em': 'DATETIME',
    }
    for coluna, definicao in colunas_extras_clientes.items():
        if coluna not in colunas_clientes:
            db_conn.execute(f"ALTER TABLE clientes ADD COLUMN {coluna} {definicao}")

    # Tabela de Segmentos Monitorados (famílias de objetos vinculadas ao plano)
    db_conn.execute('''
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
            FOREIGN KEY (cliente_id) REFERENCES clientes (id) ON DELETE CASCADE
        )
    ''')
    db_conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_cliente_segmentos_cliente ON cliente_segmentos(cliente_id)'
    )
    db_conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_cliente_segmentos_ativo ON cliente_segmentos(cliente_id, ativo)'
    )

    # 2. Tabela de Licitações / Contratos
    db_conn.execute('''
        CREATE TABLE IF NOT EXISTS contratos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cliente_id INTEGER NOT NULL,
            numero_pregao TEXT,
            orgao_entidade TEXT,
            unidade_compradora TEXT,
            localidade TEXT,
            modalidade TEXT,
            amparo_legal TEXT,
            tipo_contratacao TEXT,
            modo_disputa TEXT,
            registro_preco TEXT,
            fonte_orcamentaria TEXT,
            objeto TEXT,
            valor_estimado REAL,
            valor_proposta_inicial REAL,
            valor_proposta_final REAL,
            valor REAL,
            regime TEXT,
            fase_atual TEXT DEFAULT '01 — Fase Preparatória',
            status_contrato TEXT DEFAULT 'Disputando',
            motivo_perda TEXT,
            detalhe_perda TEXT,
            data_divulgacao DATETIME,
            data_inicio DATETIME,
            prazo_fatal DATETIME,
            data_disputa DATETIME,
            fonte TEXT,
            link_portal TEXT,
            proposta_pncp TEXT,
            data_assinatura DATE,
            vigencia_inicio DATE,
            vigencia_fim DATE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (cliente_id) REFERENCES clientes (id) ON DELETE CASCADE
        )
    ''')

    try:
        db_conn.execute("ALTER TABLE contratos ADD COLUMN data_disputa DATETIME")
    except Exception:
        pass

    # 3. Tabela de Documentos
    db_conn.execute('''
        CREATE TABLE IF NOT EXISTS documentos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cliente_id INTEGER NOT NULL,
            licitacao_id INTEGER,
            nome_original TEXT NOT NULL,
            nome_fisico TEXT NOT NULL,
            categoria TEXT NOT NULL,
            caminho_relativo TEXT NOT NULL,
            extensao TEXT,
            tamanho INTEGER,
            data_validade DATE,
            possui_validade INTEGER DEFAULT 1,
            status_validade TEXT DEFAULT 'Pendente',
            data_hora TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (cliente_id) REFERENCES clientes (id) ON DELETE CASCADE,
            FOREIGN KEY (licitacao_id) REFERENCES contratos (id) ON DELETE SET NULL
        )
    ''')

    # 4. Tabela de Histórico de Atendimento
    db_conn.execute('''
        CREATE TABLE IF NOT EXISTS historico (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cliente_id INTEGER NOT NULL,
            tipo TEXT,
            descricao TEXT NOT NULL,
            data TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (cliente_id) REFERENCES clientes (id) ON DELETE CASCADE
        )
    ''')

    # 5. Tabela de Agenda / Tarefas / Prazos Fatais
    db_conn.execute('''
        CREATE TABLE IF NOT EXISTS agenda (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cliente_id INTEGER,
            contrato_id INTEGER,
            titulo TEXT NOT NULL,
            descricao TEXT,
            data_vencimento DATETIME NOT NULL,
            prioridade TEXT DEFAULT 'Média',
            status TEXT DEFAULT 'Pendente',
            tipo TEXT DEFAULT 'Geral',
            FOREIGN KEY (cliente_id) REFERENCES clientes (id) ON DELETE SET NULL,
            FOREIGN KEY (contrato_id) REFERENCES contratos (id) ON DELETE CASCADE
        )
    ''')

    # 6. Tabela de Checklists das Fases Operacionais
    db_conn.execute('''
        CREATE TABLE IF NOT EXISTS checklists (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cliente_id INTEGER NOT NULL,
            fase TEXT NOT NULL,
            item TEXT NOT NULL,
            concluido INTEGER DEFAULT 0,
            data_vencimento DATE,
            FOREIGN KEY (cliente_id) REFERENCES clientes (id) ON DELETE CASCADE
        )
    ''')

    try:
        db_conn.execute("ALTER TABLE checklists ADD COLUMN data_upload DATE")
    except Exception:
        pass

    # 7. Nova Tabela de Análise de Projetos (IA e Radar)
    db_conn.execute('''
        CREATE TABLE IF NOT EXISTS licitacao_analise (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            radar_id INTEGER,
            cliente_id INTEGER,
            resumo_ia TEXT,
            parecer_consultor TEXT,
            decisao_cliente TEXT,
            criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (cliente_id) REFERENCES clientes (id) ON DELETE CASCADE
        )
    ''')

    # 8. Tabela de Alertas / Novidades do Monitoramento por Cliente
    db_conn.execute('''
        CREATE TABLE IF NOT EXISTS monitoramento_alertas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cliente_id INTEGER NOT NULL,
            segmento_nome TEXT,
            termo_match TEXT,
            numero_controle_pncp TEXT NOT NULL,
            numero_compra TEXT,
            ano_compra TEXT,
            orgao_entidade TEXT,
            uf TEXT,
            municipio TEXT,
            modalidade TEXT,
            objeto TEXT,
            valor_estimado REAL DEFAULT 0,
            data_publicacao TEXT,
            data_abertura TEXT,
            data_encerramento TEXT,
            url_pncp TEXT,
            indicio_me_epp INTEGER DEFAULT 0,
            motivo_me_epp TEXT,
            status TEXT DEFAULT 'nao_lida',
            notificado_email INTEGER DEFAULT 0,
            notificado_telegram INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (cliente_id) REFERENCES clientes (id) ON DELETE CASCADE,
            UNIQUE(cliente_id, numero_controle_pncp)
        )
    ''')
    db_conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_monitoramento_alertas_cliente_status ON monitoramento_alertas(cliente_id, status)'
    )

    # 09. Tabela de Prospecção de Leads por CNPJ (Filtro de Qualificação Comercial)
    db_conn.execute('''
        CREATE TABLE IF NOT EXISTS leads_prospeccao (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cnpj TEXT UNIQUE NOT NULL,
            cnpj_formatado TEXT,
            razao_social TEXT,
            nome_fantasia TEXT,
            uf TEXT,
            cnae_principal_codigo TEXT,
            cnae_principal_descricao TEXT,
            prioridade_ordem INTEGER DEFAULT 1,
            prioridade_codigo TEXT DEFAULT 'ALTA',
            prioridade_rotulo TEXT,
            recomendacao TEXT,
            constancia_rotulo TEXT,
            total_contratos INTEGER DEFAULT 0,
            valor_total REAL DEFAULT 0,
            anos_ativos TEXT,
            meses_ativos INTEGER DEFAULT 0,
            ultima_data TEXT,
            orgaos_distintos INTEGER DEFAULT 0,
            contratos_json TEXT,
            avisos_json TEXT,
            status_prospeccao TEXT DEFAULT 'Novo',
            observacoes TEXT,
            cliente_convertido_id INTEGER,
            consultado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    db_conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_leads_prospeccao_prioridade ON leads_prospeccao(prioridade_ordem, total_contratos)'
    )

    # 10. Tabela de Configuração de Notificações e Rotina Programada
    db_conn.execute('''
        CREATE TABLE IF NOT EXISTS config_notificacoes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            smtp_host TEXT DEFAULT 'smtp.gmail.com',
            smtp_port INTEGER DEFAULT 587,
            smtp_user TEXT,
            smtp_password TEXT,
            smtp_use_tls INTEGER DEFAULT 1,
            email_destino_padrao TEXT,
            email_ativo INTEGER DEFAULT 0,
            telegram_bot_token TEXT,
            telegram_chat_id TEXT,
            telegram_ativo INTEGER DEFAULT 0,
            intervalo_minutos INTEGER DEFAULT 60,
            agendamento_ativo INTEGER DEFAULT 1,
            ultima_execucao_em DATETIME,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    existe_cfg = db_conn.execute("SELECT id FROM config_notificacoes WHERE id = 1").fetchone()
    if not existe_cfg:
        db_conn.execute(
            "INSERT OR IGNORE INTO config_notificacoes (id, intervalo_minutos, agendamento_ativo) VALUES (1, 60, 1)"
        )

    # 11. Tabela de Prospecção e Acompanhamento — Empresas do Espírito Santo (CSV + CKAN ES + Enriquecimento)
    db_conn.execute('''
        CREATE TABLE IF NOT EXISTS empresas_es_prospeccao (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cnpj TEXT UNIQUE NOT NULL,
            cnpj_formatado TEXT,
            nire TEXT,
            razao_social TEXT NOT NULL,
            nome_fantasia TEXT,
            data_constituicao TEXT,
            eh_recente INTEGER DEFAULT 0,
            logradouro TEXT,
            numero TEXT,
            complemento TEXT,
            bairro TEXT,
            municipio TEXT,
            uf TEXT DEFAULT 'ES',
            cep TEXT,
            cod_natureza_juridica TEXT,
            natureza_juridica TEXT,
            porte_cadastro TEXT,
            atividade_principal TEXT,
            origem_dado TEXT DEFAULT 'CSV_LOCAL',
            descartada_pre_filtro INTEGER DEFAULT 0,
            motivo_descarte TEXT,
            atuacao_licitacao_sinalizada INTEGER DEFAULT 0,
            total_contratos_pncp INTEGER DEFAULT 0,
            valor_contratos_pncp REAL DEFAULT 0.0,
            resumo_licitacao_pncp TEXT,
            checado_licitacao_em DATETIME,
            temperatura TEXT DEFAULT 'Possível cliente',
            ultimo_contato_em TEXT,
            notas_contato TEXT,
            telefone_complementar TEXT,
            email_complementar TEXT,
            ultima_consulta_15d DATETIME,
            proxima_consulta_15d DATETIME,
            cliente_importado_id INTEGER,
            importado_em DATETIME,
            consultado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    db_conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_empresas_es_municipio ON empresas_es_prospeccao(municipio)'
    )
    db_conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_empresas_es_filtro ON empresas_es_prospeccao(descartada_pre_filtro, eh_recente, temperatura)'
    )
    db_conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_empresas_es_ciclo_15d ON empresas_es_prospeccao(proxima_consulta_15d)'
    )

    colunas_es = {
        col[1] for col in db_conn.execute("PRAGMA table_info(empresas_es_prospeccao)").fetchall()
    }
    colunas_extras_es = {
        'flag_triagem': "TEXT DEFAULT ''",
        'porte_receita': "TEXT DEFAULT ''",
        'situacao_cadastral': "TEXT DEFAULT ''",
        'motivo_situacao_cadastral': "TEXT DEFAULT ''",
        'capital_social': "REAL",
        'checado_cadastro_em': "TEXT DEFAULT ''",
        'cnaes_secundarios': "TEXT DEFAULT ''",
        'socios_qsa': "TEXT DEFAULT ''",
        'regime_tributario': "TEXT DEFAULT ''",
        'telefone_receita': "TEXT DEFAULT ''",
        'email_receita': "TEXT DEFAULT ''",
        'enriquecido_em': "TEXT DEFAULT ''",
        'prioridade_bg': "INTEGER DEFAULT 0",
        # Controle da Prospecção por E-mail Inteligente (Sniper B2B)
        'opt_out_email': "INTEGER DEFAULT 0",
        'email_invalido': "INTEGER DEFAULT 0",
        'tipo_email': "TEXT DEFAULT ''",
        'site_resumo_ia': "TEXT DEFAULT ''",
        'segmento_real_ia': "TEXT DEFAULT ''",
        'confianca_segmento_ia': "TEXT DEFAULT ''",
    }
    for coluna, definicao in colunas_extras_es.items():
        if coluna not in colunas_es:
            db_conn.execute(f"ALTER TABLE empresas_es_prospeccao ADD COLUMN {coluna} {definicao}")

    db_conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_empresas_es_cadastro ON empresas_es_prospeccao(situacao_cadastral, regime_tributario, capital_social, porte_receita)'
    )
    db_conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_empresas_es_enriquecido ON empresas_es_prospeccao(prioridade_bg, enriquecido_em, checado_cadastro_em)'
    )
    db_conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_empresas_es_email_prosp ON empresas_es_prospeccao(opt_out_email, email_invalido, tipo_email)'
    )

    # 12. Tabela de Campanha / Fila de Prospecção por E-mail (Cadência de 3 Toques + Checkpoint)
    db_conn.execute('''
        CREATE TABLE IF NOT EXISTS prospeccao_email_campanha (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            empresa_id INTEGER UNIQUE NOT NULL,
            cnpj TEXT NOT NULL,
            email_destino TEXT NOT NULL,
            tipo_email TEXT DEFAULT '',
            nome_socio TEXT DEFAULT '',
            site_url TEXT DEFAULT '',
            site_resumo TEXT DEFAULT '',
            segmento_real TEXT DEFAULT '',
            confianca_segmento TEXT DEFAULT '',
            dados_pncp_json TEXT DEFAULT '',
            status TEXT DEFAULT 'aguardando_aprovacao',
            toque_atual INTEGER DEFAULT 0,
            proximo_envio_em DATETIME,
            message_id_root TEXT DEFAULT '',
            assunto_t1 TEXT DEFAULT '',
            corpo_t1 TEXT DEFAULT '',
            corpo_t2 TEXT DEFAULT '',
            corpo_t3 TEXT DEFAULT '',
            enviado_t1_em DATETIME,
            enviado_t2_em DATETIME,
            enviado_t3_em DATETIME,
            ultimo_erro TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (empresa_id) REFERENCES empresas_es_prospeccao (id) ON DELETE CASCADE
        )
    ''')
    db_conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_prosp_email_camp_status ON prospeccao_email_campanha(status, proximo_envio_em)'
    )
    db_conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_prosp_email_camp_destino ON prospeccao_email_campanha(email_destino)'
    )

    # 13. Tabela de Mensagens / Thread da Prospecção por E-mail (Envios + Respostas IMAP)
    db_conn.execute('''
        CREATE TABLE IF NOT EXISTS prospeccao_email_mensagens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            campanha_id INTEGER NOT NULL,
            empresa_id INTEGER NOT NULL,
            direcao TEXT NOT NULL,
            toque_num INTEGER DEFAULT 0,
            remetente TEXT DEFAULT '',
            destinatario TEXT DEFAULT '',
            message_id TEXT UNIQUE,
            in_reply_to TEXT DEFAULT '',
            assunto TEXT DEFAULT '',
            corpo TEXT DEFAULT '',
            classificacao_ia TEXT DEFAULT '',
            justificativa_ia TEXT DEFAULT '',
            rascunho_resposta_ia TEXT DEFAULT '',
            novo_contato_extraido TEXT DEFAULT '',
            lida INTEGER DEFAULT 0,
            respondida_em DATETIME,
            data_hora TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (campanha_id) REFERENCES prospeccao_email_campanha (id) ON DELETE CASCADE,
            FOREIGN KEY (empresa_id) REFERENCES empresas_es_prospeccao (id) ON DELETE CASCADE
        )
    ''')
    db_conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_prosp_email_msg_camp ON prospeccao_email_mensagens(campanha_id, direcao, lida)'
    )

    # 14. Tabela de Configurações da Prospecção por E-mail (Worker, Horário Comercial e IMAP)
    db_conn.execute('''
        CREATE TABLE IF NOT EXISTS prospeccao_email_config (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ativo INTEGER DEFAULT 0,
            imap_ativo INTEGER DEFAULT 0,
            imap_host TEXT DEFAULT 'imap.gmail.com',
            imap_port INTEGER DEFAULT 993,
            imap_user TEXT DEFAULT '',
            imap_password TEXT DEFAULT '',
            nome_remetente TEXT DEFAULT 'Palmeira Licita',
            horario_inicio TEXT DEFAULT '08:30',
            horario_fim TEXT DEFAULT '17:30',
            intervalo_min_minutos INTEGER DEFAULT 4,
            intervalo_max_minutos INTEGER DEFAULT 8,
            teto_diario INTEGER DEFAULT 15,
            dias_follow_t2 INTEGER DEFAULT 4,
            dias_follow_t3 INTEGER DEFAULT 9,
            auto_enviar_resumo_interesse INTEGER DEFAULT 0,
            auto_responder_duvidas INTEGER DEFAULT 0,
            ultima_checagem_imap DATETIME,
            ultimo_envio_em DATETIME,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    existe_cfg_email = db_conn.execute("SELECT id FROM prospeccao_email_config WHERE id = 1").fetchone()
    if not existe_cfg_email:
        db_conn.execute(
            "INSERT OR IGNORE INTO prospeccao_email_config (id, ativo, imap_ativo, teto_diario) VALUES (1, 0, 0, 15)"
        )

    db_conn.commit()


def criar_tabelas_usuario():
    db = get_db()
    criar_tabelas_usuario_conexao(db)