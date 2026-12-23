from flask import Blueprint, render_template, request, redirect, url_for, flash
from database import get_db

kanban_bp = Blueprint('kanban', __name__)

FASES_LICITA = [
    'Fase 01 - Prospecção',
    'Fase 02 - Credenciamento e Habilitação',
    'Fase 03 - Análise de Edital',
    'Fase 04 - Formulação de Proposta',
    'Fase 05 - Disputa de Lances',
    'Fase 06 - Fase Recursal',
    'Fase 07 - Homologação e Contrato'
]

@kanban_bp.route('/kanban')
def kanban():
    db = get_db()
    # Busca todas as licitações ativas unidas aos dados do cliente correspondente
    contratos = db.execute("""
        SELECT c.*, cl.nome as cliente_nome, cl.empresa as cliente_empresa 
        FROM contratos c 
        JOIN clientes cl ON c.cliente_id = cl.id 
        WHERE c.status_contrato NOT IN ('Assinado', 'Concluído', 'Perdido')
    """).fetchall()
    
    # Agrupamento das licitações em suas respectivas fases do Kanban
    colunas = {fase: [] for fase in FASES_LICITA}
    for contrato in contratos:
        status = contrato['status_contrato']
        if status in colunas:
            colunas[status].append(contrato)
        else:
            # Fallback seguro para registros divergentes
            colunas[FASES_LICITA[0]].append(contrato)
            
    return render_template('kanban.html', colunas=colunas, fases=FASES_LICITA)

@kanban_bp.route('/kanban/mover/<int:contrato_id>', methods=['POST'])
def mover_kanban(contrato_id):
    novo_status = request.form.get('novo_status')
    if novo_status in FASES_LICITA:
        db = get_db()
        db.execute("UPDATE contratos SET status_contrato = ? WHERE id = ?", (novo_status, contrato_id))
        db.commit()
        flash('Fase da licitação atualizada com sucesso no Kanban!', 'success')
    else:
        flash('Fase inválida informada.', 'error')
    return redirect(url_for('kanban.kanban'))