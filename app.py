import os
import json
import io
import requests
from datetime import timedelta
from flask import Flask, jsonify, render_template, request, redirect, url_for, session, flash, send_file
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
from config import Config
from database import init_db, get_db, get_auth_db, criar_tabelas_usuario

from google_auth_oauthlib.flow import Flow
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

SCOPES = [
    'https://www.googleapis.com/auth/userinfo.profile',
    'https://www.googleapis.com/auth/userinfo.email',
    'openid',
    'https://www.googleapis.com/auth/drive.file'
]

# Libera HTTP apenas em ambiente local de desenvolvimento (nunca em produção HTTPS)
if not os.environ.get('PRODUCTION') and not os.environ.get('RENDER') and not os.environ.get('PORT'):
    os.environ['OAUTHLIB_INSECURE_TRANSPORT'] = '1'

from routes.routes_dashboard import dashboard_bp
from routes.routes_kanban import kanban_bp
from routes.routes_clientes import clientes_bp
from routes.routes_documentos import documentos_bp
from routes.routes_agenda import agenda_bp
from routes.routes_pops import pops_bp
from routes.routes_analise import analise_bp


def create_app(iniciar_workers=True):
    app = Flask(__name__)
    app.config.from_object(Config)
    app.secret_key = app.config.get('SECRET_KEY', 'palmeira-licita-secret-key-2026')

    # Reconhece HTTPS corretamente atrás do proxy reverso do EasyPanel
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    os.makedirs(app.config.get('BASE_DOCUMENTOS', 'uploads'), exist_ok=True)
    os.makedirs(os.path.join(app.root_path, 'uploads'), exist_ok=True)
    os.makedirs(os.path.join(app.root_path, 'instance'), exist_ok=True)
    os.makedirs(app.config.get('USERS_DB_DIR', os.path.join(app.root_path, 'instance', 'users')), exist_ok=True)

    init_db(app)

    # Helpers para manter credentials.json e token_*.json no volume persistente /app/instance
    def _caminho_credentials_google():
        em_instance = os.path.join(app.root_path, 'instance', 'credentials.json')
        if os.path.exists(em_instance):
            return em_instance
        return os.path.join(app.root_path, 'credentials.json')

    def _caminho_token_google(usuario_email, para_escrita=False):
        email_limpo = usuario_email.replace('@', '_at_').replace('.', '_')
        nome_arquivo = f'token_{email_limpo}.json'
        pasta_instance = os.path.join(app.root_path, 'instance')
        em_instance = os.path.join(pasta_instance, nome_arquivo)
        na_raiz = os.path.join(app.root_path, nome_arquivo)

        if para_escrita:
            os.makedirs(pasta_instance, exist_ok=True)
            return em_instance
        if os.path.exists(em_instance):
            return em_instance
        return na_raiz

    # Registro dos Blueprints Principais
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(kanban_bp)
    app.register_blueprint(clientes_bp)
    app.register_blueprint(documentos_bp)
    app.register_blueprint(agenda_bp)
    app.register_blueprint(pops_bp)
    app.register_blueprint(analise_bp)

    # Preparação segura para os novos Blueprints (Radar, Mercado, Monitoramento e Prospecção, Site Institucional)
    try:
        from routes.routes_site_integracao import site_integracao_bp
        app.register_blueprint(site_integracao_bp)
    except Exception as e:
        print(f"Aviso ao registrar ponte do Site Institucional: {e}")

    try:
        from routes.routes_radar import radar_bp
        app.register_blueprint(radar_bp)
    except ImportError:
        pass

    try:
        from routes.routes_mercado import mercado_bp
        app.register_blueprint(mercado_bp)
        if iniciar_workers:
            try:
                from servicos.mercado.sincronizador_pca import iniciar_agendador_pca
                iniciar_agendador_pca(app)
            except Exception as exc:
                print(f"Aviso ao iniciar sincronizador PCA: {exc}")
            try:
                from servicos.mercado.sincronizador_pncp_local import iniciar_sincronizador_pncp_local
                iniciar_sincronizador_pncp_local(app)
            except Exception as exc:
                print(f"Aviso ao iniciar sincronizador PNCP local: {exc}")
    except Exception as exc:
        print(f"Aviso ao carregar módulo de mercado: {exc}")

    try:
        from routes.routes_monitoramento import (
            monitoramento_bp,
            iniciar_agendador_monitoramento,
        )
        app.register_blueprint(monitoramento_bp)
        if iniciar_workers:
            iniciar_agendador_monitoramento(app)
    except Exception as exc:
        print(f"Aviso ao carregar módulo de monitoramento: {exc}")

    try:
        from routes.routes_prospeccao import prospeccao_bp
        app.register_blueprint(prospeccao_bp)
    except Exception as exc:
        print(f"Aviso ao carregar módulo de prospecção: {exc}")

    try:
        from routes.routes_prospeccao_es import prospeccao_es_bp
        app.register_blueprint(prospeccao_es_bp)
        if iniciar_workers:
            try:
                from servicos.prospeccao_es import (
                    iniciar_worker_enriquecimento_es,
                    iniciar_worker_pncp_es,
                )
                iniciar_worker_enriquecimento_es(app)
                iniciar_worker_pncp_es(app)
            except Exception as exc:
                print(f"Aviso ao iniciar workers de prospecção ES: {exc}")
    except Exception as exc:
        print(f"Aviso ao carregar módulo de prospecção ES: {exc}")

    try:
        from routes.routes_prospeccao_email import prospeccao_email_bp
        app.register_blueprint(prospeccao_email_bp)
        if iniciar_workers:
            try:
                from servicos.prospeccao_email_worker import iniciar_worker_prospeccao_email
                iniciar_worker_prospeccao_email(app)
            except Exception as exc:
                print(f"Aviso ao iniciar worker de prospecção por e-mail: {exc}")
    except Exception as exc:
        print(f"Aviso ao carregar módulo de prospecção por e-mail: {exc}")

    @app.context_processor
    def inject_google_drive_status():
        usuario_email = session.get('usuario_email')
        drive_conectado = session.get('google_drive_conectado', False)
        conta_email = session.get('google_account_email', 'Conectado')
        conta_foto = session.get('google_account_picture', None)

        # Restauração Automática do Token, E-mail e Foto a partir do arquivo no disco
        if usuario_email:
            token_path = _caminho_token_google(usuario_email)
            if os.path.exists(token_path):
                try:
                    with open(token_path, 'r') as tf:
                        t_data = json.load(tf)
                        session['google_credentials'] = t_data

                        drive_conectado = True
                        session['google_drive_conectado'] = True

                        if t_data.get('google_email'):
                            conta_email = t_data.get('google_email')
                            session['google_account_email'] = conta_email
                        if t_data.get('google_foto'):
                            conta_foto = t_data.get('google_foto')
                            session['google_account_picture'] = conta_foto
                except Exception:
                    pass

        monitoramento_nao_lidas = 0
        prospeccao_email_nao_lidas = 0
        try:
            db_ctx = get_db()
            row_nl = db_ctx.execute(
                "SELECT COUNT(*) FROM monitoramento_alertas WHERE status = 'nao_lida'"
            ).fetchone()
            monitoramento_nao_lidas = int(row_nl[0] or 0) if row_nl else 0

            row_em = db_ctx.execute(
                "SELECT COUNT(*) FROM prospeccao_email_mensagens WHERE direcao = 'recebido' AND lida = 0"
            ).fetchone()
            prospeccao_email_nao_lidas = int(row_em[0] or 0) if row_em else 0
        except Exception:
            pass

        return {
            'usuario_logado': usuario_email or conta_email,
            'usuario_nome': session.get('usuario_nome') or session.get('google_account_name', 'Usuário'),
            'drive_conectado': drive_conectado,
            'conta_email': conta_email,
            'conta_foto': conta_foto,
            'monitoramento_nao_lidas': monitoramento_nao_lidas,
            'prospeccao_email_nao_lidas': prospeccao_email_nao_lidas,
        }

    # Bloqueio de segurança: Exige login para acessar qualquer rota interna do CRM
    @app.before_request
    def verificar_autenticacao():
        rotas_publicas = [
            'auth.login', 'auth.registrar', 'auth.recuperar_senha',
            'auth_conectar', 'auth_callback', 'healthcheck', 'index',
            'politica_privacidade', 'termos_de_servico',
            'site_integracao.receber_lead_site'
        ]
        if request.endpoint in rotas_publicas or request.path.startswith('/static') or request.path in ['/', '/politica-privacidade', '/termos-de-servico']:
            return

        usuario_ativo = session.get('usuario_email')
        if not usuario_ativo:
            flash('Você precisa fazer login para acessar o sistema.', 'warning')
            return redirect(url_for('auth.login'))

    # Rota Raiz: Se deslogado, exibe a index.html; se logado, vai para o dashboard
    @app.route('/')
    def index():
        if not session.get('usuario_email'):
            return render_template('index.html', modo='login')
        return redirect(url_for('dashboard.dashboard'))

    # Blueprint de Autenticação Local (Login, Registro e Recuperação)
    from flask import Blueprint
    auth_bp = Blueprint('auth', __name__, url_prefix='/auth')

    @auth_bp.route('/login', methods=['GET', 'POST'])
    def login():
        if session.get('usuario_email'):
            return redirect(url_for('dashboard.dashboard'))

        if request.method == 'POST':
            email = request.form.get('email', '').strip().lower()
            senha = request.form.get('senha', '')
            lembrar = request.form.get('lembrar') == 'on'

            conn = get_auth_db()
            user = conn.execute("SELECT * FROM usuarios WHERE email = ?", (email,)).fetchone()
            conn.close()

            if user and check_password_hash(user['senha'], senha):
                session.permanent = lembrar
                session['usuario_email'] = user['email']
                session['usuario_nome'] = user['nome']

                # Carrega o token e perfil salvos no arquivo no momento do login
                token_path = _caminho_token_google(user['email'])
                if os.path.exists(token_path):
                    session['google_drive_conectado'] = True
                    try:
                        with open(token_path, 'r') as tf:
                            t_data = json.load(tf)
                            session['google_credentials'] = t_data
                            if t_data.get('google_email'):
                                session['google_account_email'] = t_data.get('google_email')
                            if t_data.get('google_foto'):
                                session['google_account_picture'] = t_data.get('google_foto')
                            if t_data.get('google_nome'):
                                session['google_account_name'] = t_data.get('google_nome')
                    except Exception:
                        pass

                criar_tabelas_usuario()
                flash(f"Bem-vindo de volta, {user['nome']}!", 'success')
                return redirect(url_for('dashboard.dashboard'))
            else:
                flash('E-mail ou senha incorretos.', 'error')

        return render_template('auth.html', modo='login')

    @auth_bp.route('/registrar', methods=['POST'])
    def registrar():
        nome = request.form.get('nome', '').strip()
        email = request.form.get('email', '').strip().lower()
        senha = request.form.get('senha', '')

        if not nome or not email or not senha:
            flash('Preencha todos os campos para criar sua conta.', 'error')
            return redirect(url_for('auth.login'))

        conn = get_auth_db()
        existente = conn.execute("SELECT id FROM usuarios WHERE email = ?", (email,)).fetchone()
        if existente:
            conn.close()
            flash('Este e-mail já está cadastrado. Faça login.', 'warning')
            return redirect(url_for('auth.login'))

        senha_hash = generate_password_hash(senha)
        try:
            conn.execute("INSERT INTO usuarios (nome, email, senha) VALUES (?, ?, ?)", (nome, email, senha_hash))
            conn.commit()
            conn.close()

            session.permanent = False
            session['usuario_email'] = email
            session['usuario_nome'] = nome
            criar_tabelas_usuario()

            flash('Conta criada com sucesso! Você já está conectado.', 'success')
            return redirect(url_for('dashboard.dashboard'))
        except Exception as e:
            conn.close()
            flash(f'Erro ao criar conta: {str(e)}', 'error')
            return redirect(url_for('auth.login'))

    @auth_bp.route('/recuperar-senha', methods=['GET', 'POST'])
    def recuperar_senha():
        if request.method == 'POST':
            email = request.form.get('email', '').strip().lower()
            conn = get_auth_db()
            user = conn.execute("SELECT id FROM usuarios WHERE email = ?", (email,)).fetchone()
            conn.close()

            if user:
                flash('As instruções de recuperação foram enviadas para o seu e-mail (Simulação).', 'success')
            else:
                flash('Se o e-mail estiver cadastrado, as instruções foram enviadas.', 'info')

            return redirect(url_for('auth.login'))
        return render_template('auth.html', modo='recuperar')

    app.register_blueprint(auth_bp)

    # Rota Global de Logout (Preserva a conexão do Drive ao sair)
    @app.route('/logout')
    def logout():
        session.pop('usuario_email', None)
        session.pop('usuario_nome', None)
        flash('Você saiu do sistema com segurança.', 'success')
        return redirect(url_for('index'))

    # Rota de Configurações do Perfil
    @app.route('/perfil', methods=['GET', 'POST'])
    def perfil():
        usuario_email = session.get('usuario_email')
        if not usuario_email:
            return redirect(url_for('auth.login'))

        conn = get_auth_db()
        user = conn.execute("SELECT * FROM usuarios WHERE email = ?", (usuario_email,)).fetchone()

        if request.method == 'POST':
            nova_senha = request.form.get('nova_senha')
            senha_atual = request.form.get('senha_atual')

            if nova_senha and senha_atual:
                if user and check_password_hash(user['senha'], senha_atual):
                    novo_hash = generate_password_hash(nova_senha)
                    conn.execute("UPDATE usuarios SET senha = ? WHERE email = ?", (novo_hash, usuario_email))
                    conn.commit()
                    flash('Senha alterada com sucesso!', 'success')
                else:
                    flash('A senha atual informada está incorreta.', 'error')
            conn.close()
            return redirect(url_for('perfil'))

        conn.close()
        return render_template('conta.html', user=user)

    # ========================================================
    # ROTAS DO GOOGLE OAUTH
    # ========================================================
    def get_google_flow(state=None):
        client_secrets_file = _caminho_credentials_google()
        return Flow.from_client_secrets_file(
            client_secrets_file, scopes=SCOPES, state=state,
            redirect_uri=url_for('auth_callback', _external=True)
        )

    @app.route('/auth/conectar')
    def auth_conectar():
        try:
            flow = get_google_flow()
            url_auth, state = flow.authorization_url(
                access_type='offline',
                include_granted_scopes='true',
                prompt='consent'
            )
            session['oauth_state'] = state
            session['code_verifier'] = flow.code_verifier
            return redirect(url_auth)
        except Exception as e:
            flash(f'Erro ao conectar Google: {str(e)}', 'error')
            return redirect(url_for('dashboard.dashboard'))

    @app.route('/auth/callback')
    def auth_callback():
        try:
            flow = get_google_flow(state=session.get('oauth_state'))

            if 'code_verifier' in session:
                flow.code_verifier = session['code_verifier']

            flow.fetch_token(authorization_response=request.url)
            creds = flow.credentials

            user_info = requests.get(
                'https://www.googleapis.com/oauth2/v2/userinfo',
                headers={'Authorization': f'Bearer {creds.token}'}
            ).json()
            email_google = user_info.get('email')
            foto_google = user_info.get('picture')
            nome_google = user_info.get('name')

            usuario_local = session.get('usuario_email')
            token_path_leitura = _caminho_token_google(usuario_local)
            token_path = _caminho_token_google(usuario_local, para_escrita=True)

            refresh_token_final = creds.refresh_token
            if not refresh_token_final and os.path.exists(token_path_leitura):
                try:
                    with open(token_path_leitura, 'r') as tf:
                        dados_antigos = json.load(tf)
                        refresh_token_final = dados_antigos.get('refresh_token')
                except Exception:
                    pass

            token_data = {
                'token': creds.token,
                'refresh_token': refresh_token_final,
                'token_uri': creds.token_uri,
                'client_id': creds.client_id,
                'client_secret': creds.client_secret,
                'scopes': creds.scopes,
                'google_email': email_google,
                'google_foto': foto_google,
                'google_nome': nome_google
            }

            with open(token_path, 'w') as token_file:
                json.dump(token_data, token_file)

            session['google_drive_conectado'] = True
            session['google_account_email'] = email_google
            session['google_account_name'] = nome_google
            session['google_account_picture'] = foto_google
            session['google_credentials'] = token_data

            flash(f"Google conectado com sucesso para {email_google}!", 'success')
        except Exception as e:
            flash(f'Erro no login Google: {str(e)}', 'error')
        return redirect(url_for('dashboard.dashboard'))

    @app.route('/auth/desconectar-google')
    def auth_desconectar():
        email_usuario = session.get('usuario_email')

        if email_usuario:
            token_path = _caminho_token_google(email_usuario)
            if os.path.exists(token_path):
                try:
                    os.remove(token_path)
                except Exception:
                    pass

        session.pop('google_drive_conectado', None)
        session.pop('google_account_email', None)
        session.pop('google_account_name', None)
        session.pop('google_account_picture', None)
        session.pop('google_credentials', None)

        flash('Google Drive desconectado com segurança.', 'info')
        return redirect(url_for('dashboard.dashboard'))

    # ========================================================
    # ROTAS PÚBLICAS GERAIS
    # ========================================================
    @app.route('/healthcheck')
    def healthcheck():
        return {"status": "online", "sistema": "Palmeira Licita CRM"}, 200

    @app.route('/politica-privacidade')
    def politica_privacidade():
        return render_template('politica_privacidade.html')

    @app.route('/termos-de-servico')
    def termos_de_servico():
        return render_template('termos_de_servico.html')

    @app.route('/calculadora')
    def calculadora_bdi():
        return render_template('calculadora_preco.html')

    return app


if __name__ == '__main__':
    debug_ativo = True
    # Em modo debug, inicia os workers apenas no processo filho ativo do reloader
    iniciar_bg = (not debug_ativo) or (os.environ.get('WERKZEUG_RUN_MAIN') == 'true')
    app = create_app(iniciar_workers=iniciar_bg)
    app.run(debug=debug_ativo, host='127.0.0.1', port=5000)