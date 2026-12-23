from flask import Blueprint, render_template, abort

pops_bp = Blueprint('pops', __name__)

@pops_bp.route('/pops')
def central_pops():
    return render_template('pops.html')

@pops_bp.route('/pops/manual/<int:fase_num>')
def abrir_manual(fase_num):
    if 1 <= fase_num <= 7:
        template_name = f"FASE {fase_num} - Manual Interativo.html"
        try:
            return render_template(template_name)
        except Exception:
            abort(404)
    abort(404)