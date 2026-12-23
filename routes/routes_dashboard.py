from flask import Blueprint, render_template, session, redirect, url_for, request
from database import get_db, get_radar_db

dashboard_bp = Blueprint('dashboard', __name__)

@dashboard_bp.route('/dashboard')
def dashboard():
    usuario_ativo = session.get('usuario_email') or session.get('google_account_email')
    if not usuario_ativo:
        return redirect(url_for('auth.login'))

    db = get_db()
    radar_db = get_radar_db()
    
    # Métricas Gerais
    total_clientes = db.execute("SELECT COUNT(*) FROM clientes").fetchone()[0]
    
    contratos_disputando = db.execute(
        "SELECT COUNT(*) FROM contratos WHERE status_contrato NOT IN ('Assinado', 'Concluído', 'Perdido')"
    ).fetchone()[0]
    
    contratos_assinados = db.execute(
        "SELECT COUNT(*) FROM contratos WHERE status_contrato = 'Assinado'"
    ).fetchone()[0]
    
    contratos_concluidos = db.execute(
        "SELECT COUNT(*) FROM contratos WHERE status_contrato = 'Concluído'"
    ).fetchone()[0]
    
    tarefas_pendentes = db.execute(
        "SELECT COUNT(*) FROM agenda WHERE status != 'Concluída'"
    ).fetchone()[0]
    
    clientes_recentes = db.execute(
        "SELECT * FROM clientes ORDER BY id DESC LIMIT 5"
    ).fetchall()
    
    proximos_compromissos = db.execute('''
        SELECT a.*, c.nome as cliente_nome 
        FROM agenda a 
        LEFT JOIN clientes c ON a.cliente_id = c.id 
        WHERE a.status != 'Concluída' 
        ORDER BY a.data_vencimento ASC 
        LIMIT 5
    ''').fetchall()

    # =====================================================================
    # NOVO: Busca Alertas do Chat do Pregoeiro (Tabela do CRM Principal)
    # =====================================================================
    try:
        alertas_chat = db.execute('''
            SELECT m.id, m.data_hora, m.remetente, m.mensagem, c.numero_pregao, cl.nome as cliente_nome, cl.id as cliente_id
            FROM monitoramento_chat m
            JOIN contratos c ON m.contrato_id = c.id
            JOIN clientes cl ON m.cliente_id = cl.id
            WHERE m.lida = 0
            ORDER BY m.data_hora DESC
            LIMIT 5
        ''').fetchall()
        total_alertas_chat = db.execute("SELECT COUNT(*) FROM monitoramento_chat WHERE lida = 0").fetchone()[0]
    except Exception:
        # Se a tabela ainda não existir (monitor_compras.py ainda não rodou), evita que a tela quebre
        alertas_chat = []
        total_alertas_chat = 0

    # =====================================================================
    # NOVO: Busca Contratos Prestes a Vencer (Banco de Dados Isolado do Radar)
    # =====================================================================
    try:
        contratos_vencendo = radar_db.execute('''
            SELECT orgao, objeto, valor_contrato, empresa_fornecedora, data_fim, link_pncp 
            FROM contratos_vigentes 
            ORDER BY data_fim ASC 
            LIMIT 5
        ''').fetchall()
    except Exception:
        # Se a tabela estiver vazia, passa em branco
        contratos_vencendo = []

    return render_template('dashboard.html',
                           total_clientes=total_clientes,
                           contratos_disputando=contratos_disputando,
                           contratos_assinados=contratos_assinados,
                           contratos_concluidos=contratos_concluidos,
                           tarefas_pendentes=tarefas_pendentes,
                           clientes_recentes=clientes_recentes,
                           proximos_compromissos=proximos_compromissos,
                           alertas_chat=alertas_chat,
                           total_alertas_chat=total_alertas_chat,
                           contratos_vencendo=contratos_vencendo)

# Rota para dar baixa na mensagem do pregoeiro após você visualizá-la
@dashboard_bp.route('/dashboard/marcar-lida/<int:msg_id>', methods=['POST'])
def marcar_mensagem_lida(msg_id):
    db = get_db()
    try:
        db.execute("UPDATE monitoramento_chat SET lida = 1 WHERE id = ?", (msg_id,))
        db.commit()
    except Exception:
        pass
    return redirect(url_for('dashboard.dashboard'))