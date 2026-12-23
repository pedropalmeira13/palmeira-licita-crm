import os
import sys
import re
from pathlib import Path
from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app
from werkzeug.utils import secure_filename
from database import get_db

# FORÇA O PYTHON A ENXERGAR A RAIZ DO PROJETO ANTES DE IMPORTAR
caminho_raiz = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if caminho_raiz not in sys.path:
    sys.path.insert(0, caminho_raiz)

from servicos.ia_gemini import analisar_edital_pdf

analise_bp = Blueprint('analise', __name__)

# =========================================================================
# MOTOR DA MATRIZ GO / NO-GO (CRUZAMENTO DE DADOS)
# =========================================================================

def extrair_valor_numerico(texto):
    """
    Função inteligente que busca no texto da IA números de moedas (R$),
    porcentagens ou dias isolados, ignorando textos genéricos, sigilosos
    e referências a leis/artigos/decretos (ex.: Lei 14.133/2021).
    """
    if not texto or not isinstance(texto, str):
        return None

    texto_min = texto.lower().strip()
    termos_ignorar = (
        'não informado', 'nao informado',
        'não localizado', 'nao localizado',
        'não exige', 'nao exige',
        'não aplicável', 'nao aplicavel',
        'sigiloso', 'n/a', 'nenhum', 'nenhuma',
    )
    if any(x in texto_min for x in termos_ignorar):
        return None

    # Remove referências legais para não extrair números de leis (ex.: 14.133/2021, art. 24)
    texto_limpo = re.sub(
        r'(?:lei(?:\s+federal|\s+complementar|\s+municipal)?|decreto(?:\s+municipal|\s+federal)?|art\.?|artigo|inciso|item|itens)\s*(?:n[º°.]*\s*)?[\d./-]+',
        ' ',
        texto,
        flags=re.IGNORECASE,
    )

    # Tenta buscar formato monetário/financeiro (ex: R$ 1.500.000,00 ou 1.500,00)
    match_moeda = re.search(r'(?:R\$)?\s*((\d{1,3}(?:\.\d{3})*),\d{2})', texto_limpo)
    if match_moeda:
        num_str = match_moeda.group(1).replace('.', '').replace(',', '.')
        try:
            return float(num_str)
        except Exception:
            pass

    # Tenta decimais comuns (ex: 1,5 ou 1.5)
    match_decimal = re.search(r'(\d+)[.,](\d+)', texto_limpo)
    if match_decimal:
        num_str = f"{match_decimal.group(1)}.{match_decimal.group(2)}"
        try:
            return float(num_str)
        except Exception:
            pass

    # Tenta números inteiros puros (ex: 30)
    match_int = re.search(r'(\d+)', texto_limpo)
    if match_int:
        try:
            return float(match_int.group(1))
        except Exception:
            pass

    return None


def processar_matriz_go_nogo(cliente, cnaes, resultado_ia):
    """
    Recebe os dados brutos da IA, extrai métricas vitais e as confronta
    com o perfil de risco do cliente.
    """
    flags = {
        'red': [],
        'yellow': [],
        'green': []
    }

    if not resultado_ia:
        return flags

    # 1. LIMITES DE VALOR
    val_est_str = str(resultado_ia.get('valores_e_quantidades', {}).get('valor_estimado_global', '') or '')
    val_min = cliente.get('valor_minimo', 0.0) or 0.0
    val_max = cliente.get('valor_maximo', 0.0) or 0.0

    if 'sigilos' in val_est_str.lower():
        flags['yellow'].append("Orçamento estimado sigiloso. Necessária composição própria de custos para validar a margem.")
    else:
        valor_estimado = extrair_valor_numerico(val_est_str)
        if valor_estimado:
            if val_min > 0 and valor_estimado < val_min:
                flags['red'].append(f"Valor Global do Edital (R$ {valor_estimado:,.2f}) está ABAIXO do piso exigido pelo cliente (R$ {val_min:,.2f}).")
            elif val_max > 0 and valor_estimado > val_max:
                flags['red'].append(f"Valor Global do Edital (R$ {valor_estimado:,.2f}) ULTRAPASSA o teto máximo operacional (R$ {val_max:,.2f}).")
            else:
                flags['green'].append(f"Valor Global (R$ {valor_estimado:,.2f}) está dentro da viabilidade do cliente.")
        else:
            flags['yellow'].append("Valor estimado global não localizado objetivamente. Necessária verificação manual.")

    # 2. FÔLEGO DE CAIXA (PAGAMENTO)
    pag_str = resultado_ia.get('pagamento', {}).get('prazo_pagamento', '')
    dias_pagamento = extrair_valor_numerico(pag_str)
    folego = cliente.get('folego_caixa', 30) or 30

    if dias_pagamento:
        if dias_pagamento > folego:
            flags['red'].append(f"Prazo de pagamento do órgão ({int(dias_pagamento)} dias) EXCEDE o fôlego de caixa do cliente ({folego} dias).")
        elif dias_pagamento >= (folego * 0.8):
            flags['yellow'].append(f"Prazo de pagamento ({int(dias_pagamento)} dias) consome quase todo o fôlego financeiro ({folego} dias).")
        else:
            flags['green'].append(f"Prazo de pagamento ({int(dias_pagamento)} dias) é plenamente compatível com o fluxo de caixa.")
    else:
        flags['yellow'].append("Prazo exato de pagamento não explícito. Risco moderado de imobilização de capital.")

    # 3. ÍNDICES CONTÁBEIS (ILC, ISG, PL)
    ilc_cliente = cliente.get('ilc', 1.0) or 1.0
    ilc_edital = extrair_valor_numerico(resultado_ia.get('habilitacao_economico_financeira', {}).get('liquidez_corrente', ''))

    if ilc_edital:
        if ilc_cliente < ilc_edital:
            flags['red'].append(f"Índice de Liquidez Corrente reprovado (Cliente: {ilc_cliente} | Exigido: {ilc_edital}).")
        else:
            flags['green'].append("Índice de Liquidez Corrente (ILC) aprovado.")

    isg_cliente = cliente.get('isg', 1.0) or 1.0
    isg_edital = extrair_valor_numerico(resultado_ia.get('habilitacao_economico_financeira', {}).get('solvencia_geral', ''))

    if isg_edital:
        if isg_cliente < isg_edital:
            flags['red'].append(f"Índice de Solvência Geral reprovado (Cliente: {isg_cliente} | Exigido: {isg_edital}).")
        else:
            flags['green'].append("Índice de Solvência Geral (ISG) aprovado.")

    pl_cliente = cliente.get('patrimonio_liquido', 0.0) or 0.0
    pl_edital = extrair_valor_numerico(resultado_ia.get('habilitacao_economico_financeira', {}).get('patrimonio_liquido', ''))
    cap_edital = extrair_valor_numerico(resultado_ia.get('habilitacao_economico_financeira', {}).get('capital_social', ''))

    pl_exigido = pl_edital if pl_edital else (cap_edital if cap_edital else None)
    if pl_exigido:
        if pl_cliente < pl_exigido:
            flags['red'].append(f"Patrimônio Líquido reprovado (Cliente tem R$ {pl_cliente:,.2f} | Edital exige R$ {pl_exigido:,.2f}).")
        else:
            flags['green'].append("Patrimônio Líquido / Capital Social aprovado.")

    # 4. RAIOS DE ATUAÇÃO
    municipio_loc = str(resultado_ia.get('local_execucao', {}).get('municipio', '') or '').strip()
    uf_loc = str(resultado_ia.get('local_execucao', {}).get('uf', '') or '').strip()
    loc_str = f"{municipio_loc} {uf_loc}".strip().lower()

    raio_inviavel = (cliente.get('raio_inviavel') or '').lower()
    raio_prio = (cliente.get('raio_prioritario') or '').lower()

    if loc_str and not any(x in loc_str for x in ('não informado', 'não localizado', 'nao localizado', '-')):
        inviaveis = [r.strip() for r in raio_inviavel.split(',') if r.strip()]
        prioritarios = [r.strip() for r in raio_prio.split(',') if r.strip()]

        is_inviavel = any(inv in loc_str for inv in inviaveis) if inviaveis else False
        if is_inviavel:
            flags['red'].append(f"Local de execução ({loc_str.title()}) está na lista de áreas INVIÁVEIS do cliente.")
        else:
            is_prio = any(p in loc_str for p in prioritarios) if prioritarios else False
            if is_prio:
                flags['green'].append(f"Local de execução ({loc_str.title()}) consta na lista de áreas PRIORITÁRIAS.")
            else:
                flags['yellow'].append(f"Local ({loc_str.title()}) não consta nas prioridades. Prever custo extra de deslocamento.")

    # 5. COMPATIBILIDADE DE CNAE
    comp = resultado_ia.get('compatibilidade_atividade', {}) or {}
    cnae_exigido = str(comp.get('exige_cnae') or comp.get('exigencia_cnae') or '').strip().lower()
    if cnae_exigido and not any(x in cnae_exigido for x in ('não exige', 'não informado', 'não localizado', 'nao localizado', 'n/a', '-')):
        codigos_cliente = [c['codigo_cnae'] for c in cnaes]
        tem_cnae = any(cnae in cnae_exigido for cnae in codigos_cliente)

        if tem_cnae:
            flags['green'].append("CNAE da empresa confere com as exigências técnicas do edital.")
        else:
            flags['yellow'].append("Edital exige CNAE específico, mas não houve um 'match' com os códigos salvos do cliente. Exige auditoria manual.")

    return flags


# =========================================================================
# ROTA PRINCIPAL DA ANÁLISE
# =========================================================================

@analise_bp.route('/clientes/<int:cliente_id>/analise-ia', methods=['GET', 'POST'])
def analisar_edital(cliente_id):
    db = get_db()
    cliente_row = db.execute("SELECT * FROM clientes WHERE id = ?", (cliente_id,)).fetchone()

    if not cliente_row:
        flash('Cliente não encontrado.', 'error')
        return redirect(url_for('clientes.listar_clientes'))

    # Converte o sqlite3.Row em dicionário padrão para permitir o uso de .get()
    cliente = dict(cliente_row)

    # Puxa os CNAEs vinculados para a verificação do motor
    cnaes = db.execute("SELECT * FROM cliente_cnaes WHERE cliente_id = ?", (cliente_id,)).fetchall()

    resultado_ia = None
    matriz_decisao = None

    if request.method == 'POST':
        if 'arquivo_pdf' not in request.files:
            flash('Nenhum edital enviado.', 'error')
            return redirect(request.url)

        file = request.files['arquivo_pdf']
        if file.filename == '':
            flash('Nenhum edital selecionado.', 'error')
            return redirect(request.url)

        if file and file.filename.lower().endswith('.pdf'):
            try:
                # Salva temporariamente
                filename = secure_filename(file.filename)
                upload_folder = Path(current_app.config.get('BASE_DOCUMENTOS', 'uploads')) / 'temp_ia'
                upload_folder.mkdir(parents=True, exist_ok=True)
                filepath = upload_folder / filename
                file.save(str(filepath))

                # Monta perfil contextual para a IA usar durante a leitura do texto livre
                perfil_texto = (
                    f"Regiões Prioritárias: {cliente.get('raio_prioritario') or 'Não informado'}. "
                    f"Regiões Inviáveis: {cliente.get('raio_inviavel') or 'Não informado'}. "
                    f"Valor Mínimo Aceitável: R$ {cliente.get('valor_minimo') or 0}. "
                    f"Valor Teto Máximo: R$ {cliente.get('valor_maximo') or 'Sem limite'}."
                )

                resultado_ia = analisar_edital_pdf(str(filepath), perfil_cliente_texto=perfil_texto)

                # ACIONA O MOTOR DE DECISÃO E CRIA A MATRIZ DE BANDEIRAS
                if resultado_ia:
                    matriz_decisao = processar_matriz_go_nogo(cliente, cnaes, resultado_ia)

                flash('Leitura do Edital e cruzamento na Matriz Go/No-Go concluídos com sucesso!', 'success')

            except Exception as e:
                flash(f'Erro durante a leitura da IA: {str(e)}', 'error')
            finally:
                if 'filepath' in locals() and filepath.exists():
                    filepath.unlink()
        else:
            flash('Por favor, envie apenas arquivos no formato PDF.', 'error')

    # Retorna também a matriz calculada para a tela
    return render_template(
        'analise_edital.html',
        cliente=cliente,
        resultado_ia=resultado_ia,
        matriz_decisao=matriz_decisao
    )