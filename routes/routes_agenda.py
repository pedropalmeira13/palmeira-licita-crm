from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from database import get_db
from datetime import datetime

agenda_bp = Blueprint('agenda', __name__)

@agenda_bp.route('/agenda')
def listar_agenda():
    db = get_db()
    status_filtro = request.args.get('status', 'Pendente')
    agora = datetime.now()
    
    if status_filtro == 'Todos':
        tarefas_raw = db.execute('''
            SELECT a.*, c.nome as cliente_nome 
            FROM agenda a 
            LEFT JOIN clientes c ON a.cliente_id = c.id 
            ORDER BY a.data_vencimento ASC
        ''').fetchall()
    else:
        tarefas_raw = db.execute('''
            SELECT a.*, c.nome as cliente_nome 
            FROM agenda a 
            LEFT JOIN clientes c ON a.cliente_id = c.id 
            WHERE a.status = ? 
            ORDER BY a.data_vencimento ASC
        ''', (status_filtro,)).fetchall()

    # Processa as horas restantes para habilitar o alerta visual por cores no frontend
    tarefas = []
    for row in tarefas_raw:
        t = dict(row)
        data_venc = t.get('data_vencimento')
        if data_venc:
            try:
                # Trata formatos com data e hora ou apenas data
                if 'T' in str(data_venc):
                    dt_venc = datetime.strptime(str(data_venc), '%Y-%m-%dT%H:%M')
                elif ' ' in str(data_venc):
                    dt_venc = datetime.strptime(str(data_venc), '%Y-%m-%d %H:%M:%S')
                else:
                    dt_venc = datetime.strptime(str(data_venc), '%Y-%m-%d')
                
                t['horas_restantes'] = (dt_venc - agora).total_seconds() / 3600
            except Exception:
                t['horas_restantes'] = 999
        else:
            t['horas_restantes'] = 999
            
        tarefas.append(t)

    clientes = db.execute("SELECT id, nome FROM clientes ORDER BY nome ASC").fetchall()

    return render_template('agenda.html', tarefas=tarefas, clientes=clientes, status_filtro=status_filtro)

@agenda_bp.route('/api/eventos_agenda')
def api_eventos_agenda():
    db = get_db()
    tarefas = db.execute('''
        SELECT a.id, a.titulo, a.data_vencimento, a.prioridade, a.cliente_id 
        FROM agenda a 
        WHERE a.status != 'Concluída'
    ''').fetchall()
    
    eventos = []
    for t in tarefas:
        # Define a cor do evento baseado na prioridade
        cor = "#27ae60" # Verde (Baixa / Padrão)
        if t['prioridade'] == 'Alta':
            cor = "#e74c3c" # Vermelho para prazos fatais/disputas
        elif t['prioridade'] == 'Média':
            cor = "#d4ac0d" # Dourado/Amarelo
            
        url_destino = f"/clientes/{t['cliente_id']}" if t['cliente_id'] else "#"
        
        eventos.append({
            'title': t['titulo'],
            'start': t['data_vencimento'],
            'color': cor,
            'url': url_destino
        })
        
    return jsonify(eventos)

@agenda_bp.route('/agenda/nova', methods=['POST'])
def criar_tarefa():
    cliente_id = request.form.get('cliente_id')
    cliente_id = int(cliente_id) if cliente_id else None
    titulo = request.form.get('titulo')
    descricao = request.form.get('descricao')
    data_vencimento = request.form.get('data_vencimento')
    prioridade = request.form.get('prioridade', 'Média')

    if not titulo or not data_vencimento:
        flash('Título e data de vencimento são obrigatórios para a tarefa.', 'error')
        return redirect(url_for('agenda.listar_agenda'))

    db = get_db()
    db.execute(
        "INSERT INTO agenda (cliente_id, titulo, descricao, data_vencimento, prioridade, status) VALUES (?, ?, ?, ?, ?, 'Pendente')",
        (cliente_id, titulo, descricao, data_vencimento, prioridade)
    )
    db.commit()
    flash('Compromisso ou prazo adicionado à agenda com sucesso!', 'success')
    return redirect(url_for('agenda.listar_agenda'))

@agenda_bp.route('/agenda/<int:tarefa_id>/concluir', methods=['POST'])
def concluir_tarefa(tarefa_id):
    db = get_db()
    db.execute("UPDATE agenda SET status = 'Concluída' WHERE id = ?", (tarefa_id,))
    db.commit()
    flash('Tarefa marcada como concluída!', 'success')
    return redirect(url_for('agenda.listar_agenda'))

@agenda_bp.route('/agenda/<int:tarefa_id>/excluir', methods=['POST'])
def excluir_tarefa(tarefa_id):
    db = get_db()
    db.execute("DELETE FROM agenda WHERE id = ?", (tarefa_id,))
    db.commit()
    flash('Tarefa removida da agenda.', 'success')
    return redirect(url_for('agenda.listar_agenda'))