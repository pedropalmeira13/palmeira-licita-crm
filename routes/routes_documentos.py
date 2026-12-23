import os
from pathlib import Path
from flask import Blueprint, render_template, request, redirect, url_for, flash, send_from_directory, current_app
from werkzeug.utils import secure_filename
from database import get_db

documentos_bp = Blueprint('documentos', __name__)

EXTENSOES_PERMITIDAS = {'pdf', 'doc', 'docx', 'xls', 'xlsx', 'png', 'jpg', 'jpeg', 'zip', 'rar'}

def arquivo_permitido(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in EXTENSOES_PERMITIDAS

@documentos_bp.route('/clientes/<int:cliente_id>/documentos/upload', methods=['POST'])
def upload_documento(cliente_id):
    db = get_db()
    cliente = db.execute("SELECT * FROM clientes WHERE id = ?", (cliente_id,)).fetchone()
    if not cliente:
        flash('Cliente não encontrado.', 'error')
        return redirect(url_for('leads.listar_clientes'))

    if 'arquivo' not in request.files:
        flash('Nenhum arquivo enviado.', 'error')
        return redirect(url_for('leads.detalhes_cliente', cliente_id=cliente_id))

    file = request.files['arquivo']
    categoria = request.form.get('categoria', 'Outros') # 'Editais', 'Documentos', 'Propostas', 'Contratos', 'Outros'

    if file.filename == '':
        flash('Nenhum arquivo selecionado.', 'error')
        return redirect(url_for('leads.detalhes_cliente', cliente_id=cliente_id))

    if file and arquivo_permitido(file.filename):
        nome_original = secure_filename(file.filename)
        extensao = nome_original.rsplit('.', 1)[1].lower()
        
        # Garante que a pasta física do cliente no Desktop existe
        base_dir = Path(cliente['pasta_path']) if cliente['pasta_path'] else Path(current_app.config.get('BASE_DOCUMENTOS')) / cliente['nome']
        pasta_categoria = base_dir / categoria
        pasta_categoria.mkdir(parents=True, exist_ok=True)

        # Evita sobrescrever arquivo com mesmo nome gerando sufixo se necessário
        nome_fisico = nome_original
        caminho_absoluto = pasta_categoria / nome_fisico
        contador = 1
        while caminho_absoluto.exists():
            nome_base, ext = os.path.splitext(nome_original)
            nome_fisico = f"{nome_base}_{contador}{ext}"
            caminho_absoluto = pasta_categoria / nome_fisico
            contador += 1

        try:
            file.save(str(caminho_absoluto))
            tamanho = caminho_absoluto.stat().st_size
            caminho_relativo = str(Path(categoria) / nome_fisico)

            db.execute(
                "INSERT INTO documentos (cliente_id, nome_original, nome_fisico, categoria, caminho_relativo, extensao, tamanho) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (cliente_id, nome_original, nome_fisico, categoria, caminho_relativo, extensao, tamanho)
            )
            db.commit()
            flash('Documento enviado e armazenado com sucesso na pasta do cliente!', 'success')
        except Exception as e:
            flash(f'Erro ao salvar o arquivo fisicamente: {str(e)}', 'error')
    else:
        flash('Tipo de arquivo não permitido.', 'error')

    return redirect(url_for('leads.detalhes_cliente', cliente_id=cliente_id))

@documentos_bp.route('/documentos/download/<int:documento_id>')
def download_documento(documento_id):
    db = get_db()
    doc = db.execute('''
        SELECT d.*, c.pasta_path, c.nome as cliente_nome 
        FROM documentos d 
        JOIN clientes c ON d.cliente_id = c.id 
        WHERE d.id = ?
    ''', (documento_id,)).fetchone()

    if not doc:
        flash('Documento não encontrado no sistema.', 'error')
        return redirect(url_for('leads.listar_clientes'))

    base_dir = Path(doc['pasta_path']) if doc['pasta_path'] else Path(current_app.config.get('BASE_DOCUMENTOS')) / doc['cliente_nome']
    caminho_completo_arquivo = base_dir / doc['caminho_relativo']

    # Proteção estrita contra path traversal e validação de existência
    if not caminho_completo_arquivo.resolve().is_relative_path(base_dir.resolve()) and not str(caminho_completo_arquivo.resolve()).startswith(str(base_dir.resolve())):
        flash('Acesso negado por violação de segurança de diretório.', 'error')
        return redirect(url_for('leads.listar_clientes'))

    if not caminho_completo_arquivo.exists():
        flash('O arquivo físico não foi encontrado no diretório do computador.', 'error')
        return redirect(url_for('leads.detalhes_cliente', cliente_id=doc['cliente_id']))

    diretorio_servir = caminho_completo_arquivo.parent
    nome_arquivo_servir = caminho_completo_arquivo.name

    return send_from_directory(directory=str(diretorio_servir), path=nome_arquivo_servir, as_attachment=True, download_name=doc['nome_original'])