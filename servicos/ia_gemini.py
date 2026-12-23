import os
import json
import re
import time
import requests
from flask import current_app
from google import genai
from google.genai import types


# Fila de modelos Gemini ativos na conta (Free Tier)
MODELOS_GEMINI = [
    "gemini-3.8-flash",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
]

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODELO_PADRAO = "openai/gpt-oss-120b"

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_MODELO_PADRAO = "openrouter/free"

_INDICE_CATALOGO_CACHE = None

_BASE_PROJETO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PASTA_CATALOGO_OFICIAL = os.path.join(_BASE_PROJETO, "instance", "catalogo_oficial")


def _schema_edital_padrao(valor_texto="Não localizado no edital"):
    """Retorna o esqueleto completo das 17 seções esperadas pelo template analise_edital.html."""
    v = valor_texto
    return {
        "identificacao": {
            "orgao_entidade": v, "unidade_compradora": v, "numero_licitacao": v,
            "numero_processo": v, "modalidade": v, "tipo_contratacao": v,
            "modo_disputa": v, "registro_preco": v, "amparo_legal": v,
            "localidade": v, "data_publicacao": v, "data_sessao": v,
        },
        "objeto": {
            "ramo_e_tipo": v, "resumo_objeto": v, "descricao_detalhada": v,
            "tipo_fornecimento": v, "servico_continuado": v, "vigencia_contratual": v,
        },
        "valores_e_quantidades": {
            "valor_estimado_global": v, "valor_maximo": v, "quantidade_total": v,
            "unidades_medida": v, "valores_unitarios": v, "quantidades_por_item": v,
        },
        "prazos": {
            "prazo_entrega": v, "prazo_execucao": v, "prazo_inicio": v,
            "vigencia": v, "prazo_validade_proposta": v, "outros_prazos_relevantes": v,
        },
        "local_execucao": {
            "municipio": v, "uf": v, "endereco": v, "regiao": v,
            "exige_presenca_local": v, "exige_estabelecimento_local": v,
            "distancia_ou_raio": v, "condicoes_deslocamento": v,
        },
        "habilitacao_tecnica": {
            "exige_qualificacao_tecnica": v, "atestados_exigidos": [],
            "quantitativos_minimos": [], "percentuais_minimos": [],
            "objetos_dos_atestados": [], "unidades_medida": [],
            "registro_profissional": v, "conselho_profissional": v,
            "cat_art_rrt": v, "certificacoes": [], "licencas": [],
            "responsavel_tecnico": v, "equipe_minima": v, "outras_exigencias": [],
        },
        "habilitacao_economico_financeira": {
            "exige_qualificacao_economica": v, "balanco_patrimonial": v,
            "balanco_abertura": v, "liquidez_corrente": v, "liquidez_geral": v,
            "solvencia_geral": v, "patrimonio_liquido": v, "capital_social": v,
            "capital_circulante": v, "garantia_proposta": v,
            "garantia_contratual": v, "percentual_garantia": v, "outras_exigencias": [],
        },
        "habilitacao_fiscal_social_trabalhista": {
            "certidao_federal": v, "certidao_estadual": v, "certidao_municipal": v,
            "fgts": v, "trabalhista": v, "outras_certidoes": [], "outras_exigencias": [],
        },
        "compatibilidade_atividade": {
            "exige_cnae": v, "exige_objeto_social": v,
            "atividade_economica_exigida": v,
            "compatibilidade_empresarial_mencionada": v,
            "outras_restricoes_atividade": [],
        },
        "operacao_e_capacidade": {
            "quantidade_profissionais": v, "equipamentos_exigidos": [],
            "veiculos_exigidos": [], "estrutura_fisica": v, "capacidade_minima": v,
            "volume_operacional": v, "frequencia_servicos": v,
            "jornada_atendimento": v, "plantao": v, "outros_requisitos_operacionais": [],
        },
        "amostras_e_demonstracoes": {
            "exige_amostra": v, "momento_apresentacao": v, "prazo": v,
            "criterios_aprovacao": v, "prova_conceito": v, "demonstracao": v,
            "consequencia_reprovacao": v,
        },
        "marcas_e_modelos": {
            "exige_marca": v, "marca_referencia": v, "aceita_similar": v,
            "criterios_equivalencia": v, "justificativa_marca": v,
        },
        "precificacao": {
            "impacto_precificacao": v, "custos_obrigatorios": [],
            "custos_operacionais": [], "custos_logisticos": [],
            "custos_equipamentos": [], "custos_mao_obra": [],
            "tributos_mencionados": [], "reajuste": v, "repactuacao": v,
            "indice_reajuste": v, "outros_fatores": [],
        },
        "pagamento": {
            "prazo_pagamento": v, "condicoes_pagamento": v, "medicao": v,
            "aceite": v, "retencoes": v, "documentacao_pagamento": v,
            "outras_condicoes": [],
        },
        "riscos_e_restricoes": {
            "clausulas_relevantes": [], "possiveis_restricoes": [],
            "riscos_operacionais": [], "riscos_financeiros": [],
            "riscos_documentais": [], "riscos_contratuais": [], "pontos_atencao": [],
        },
        "dados_para_matriz_gonogo": {
            "requisitos_eliminatorios_identificados": [], "requisitos_quantificaveis": [],
            "requisitos_documentais": [], "requisitos_tecnicos": [],
            "requisitos_economicos": [], "requisitos_operacionais": [],
            "requisitos_geograficos": [], "requisitos_cnae": [],
            "informacoes_necessarias_para_decisao": [],
        },
        "observacoes": {
            "informacoes_nao_localizadas": [], "documentos_analisados": [],
            "limitacoes_da_analise": [],
        },
    }


def _normalizar_resultado_edital(dados_brutos):
    """
    Garante que o dicionário retornado pela IA contenha todas as 17 seções e campos
    esperados pelo Jinja2, evitando UndefinedError (HTTP 500).
    """
    base = _schema_edital_padrao()
    if not isinstance(dados_brutos, dict):
        return base

    for secao, campos_padrao in base.items():
        recebido = dados_brutos.get(secao)
        if not isinstance(recebido, dict):
            continue
        for chave, valor_padrao in campos_padrao.items():
            val = recebido.get(chave)
            if val is None or val == "":
                continue
            if isinstance(valor_padrao, list):
                if isinstance(val, list):
                    base[secao][chave] = val
                elif isinstance(val, str) and val.strip():
                    base[secao][chave] = [val.strip()]
            else:
                base[secao][chave] = str(val).strip()
    return base


def _obter_api_key():
    api_key = current_app.config.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY")
    if not api_key or api_key == "COLE_SUA_CHAVE_AIZA_AQUI":
        raise ValueError("Chave da API do Gemini não configurada.")
    return api_key


def _obter_groq_config():
    api_key = (
        current_app.config.get("GROQ_API_KEY")
        or os.environ.get("GROQ_API_KEY")
        or ""
    ).strip()
    modelo = (
        current_app.config.get("GROQ_MODEL")
        or os.environ.get("GROQ_MODEL")
        or GROQ_MODELO_PADRAO
    ).strip()
    return api_key, modelo


def _obter_openrouter_config():
    api_key = (
        current_app.config.get("OPENROUTER_API_KEY")
        or os.environ.get("OPENROUTER_API_KEY")
        or ""
    ).strip()
    modelo = (
        current_app.config.get("OPENROUTER_MODEL")
        or os.environ.get("OPENROUTER_MODEL")
        or OPENROUTER_MODELO_PADRAO
    ).strip()
    return api_key, modelo


def _extrair_json_texto(texto):
    """Extrai objeto JSON mesmo que venha envolvido em blocos ```json ou texto extra."""
    bruto = (texto or "").strip()
    if not bruto:
        raise ValueError("Resposta vazia do provedor de IA.")

    try:
        return json.loads(bruto)
    except Exception:
        pass

    sem_cerca = re.sub(
        r"^```(?:json)?\s*|\s*```$", "", bruto, flags=re.IGNORECASE | re.MULTILINE
    ).strip()
    try:
        return json.loads(sem_cerca)
    except Exception:
        pass

    inicio = sem_cerca.find("{")
    fim = sem_cerca.rfind("}")
    if inicio != -1 and fim != -1 and fim > inicio:
        return json.loads(sem_cerca[inicio : fim + 1])

    raise ValueError("Não foi possível interpretar JSON válido na resposta da IA.")


def _gerar_json_via_groq(prompt_texto, timeout=30):
    """Fallback rápido e gratuito via Groq."""
    api_key, modelo = _obter_groq_config()
    if not api_key:
        raise RuntimeError("Chave GROQ_API_KEY não configurada.")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": modelo,
        "messages": [
            {
                "role": "system",
                "content": "Você responde exclusivamente em JSON puro e válido, sem markdown nem comentários extras.",
            },
            {
                "role": "user",
                "content": prompt_texto,
            },
        ],
        "temperature": 0.1,
    }

    resp = requests.post(GROQ_URL, headers=headers, json=payload, timeout=timeout)
    if resp.status_code != 200:
        raise RuntimeError(f"Groq HTTP {resp.status_code}: {resp.text[:300]}")

    dados = resp.json()
    escolhas = dados.get("choices") or []
    if not escolhas:
        raise RuntimeError("Groq retornou lista de escolhas vazia.")

    mensagem = (escolhas[0].get("message") or {}).get("content") or ""
    return _extrair_json_texto(mensagem)


def _gerar_json_via_openrouter(prompt_texto, timeout=30):
    """Segundo fallback gratuito via OpenRouter."""
    api_key, modelo = _obter_openrouter_config()
    if not api_key or api_key == "COLE_SUA_CHAVE_OPENROUTER_AQUI":
        raise RuntimeError("Chave OPENROUTER_API_KEY não configurada.")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "[https://palmeiralicita.com.br](https://palmeiralicita.com.br)",
        "X-Title": "Palmeira Licita CRM",
    }
    payload = {
        "model": modelo,
        "messages": [
            {
                "role": "system",
                "content": "Você responde exclusivamente em JSON puro e válido, sem markdown nem comentários extras.",
            },
            {
                "role": "user",
                "content": prompt_texto,
            },
        ],
        "temperature": 0.1,
    }

    resp = requests.post(OPENROUTER_URL, headers=headers, json=payload, timeout=timeout)
    if resp.status_code != 200:
        raise RuntimeError(f"OpenRouter HTTP {resp.status_code}: {resp.text[:300]}")

    dados = resp.json()
    escolhas = dados.get("choices") or []
    if not escolhas:
        raise RuntimeError("OpenRouter retornou lista de escolhas vazia.")

    mensagem = (escolhas[0].get("message") or {}).get("content") or ""
    if isinstance(mensagem, list):
        partes = [
            p.get("text", "") if isinstance(p, dict) else str(p)
            for p in mensagem
        ]
        mensagem = "".join(partes)

    return _extrair_json_texto(mensagem)


def _gerar_conteudo_com_fallback(client, contents, config):
    """
    Chama o Gemini percorrendo MODELOS_GEMINI.
    Se der 404 ou cota diária (RESOURCE_EXHAUSTED / 429), pula imediatamente
    para o próximo modelo sem desperdiçar tempo.
    """
    ultimo_erro = None
    for modelo in MODELOS_GEMINI:
        for tentativa in range(2):
            try:
                return client.models.generate_content(
                    model=modelo,
                    contents=contents,
                    config=config,
                )
            except Exception as exc:
                ultimo_erro = exc
                msg = str(exc).upper()
                if "404" in msg or "NOT_FOUND" in msg or "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                    break
                if ("503" in msg or "OVERLOADED" in msg or "UNAVAILABLE" in msg) and tentativa == 0:
                    time.sleep(1)
                    continue
                break
    raise ultimo_erro


def _aguardar_arquivo_gemini(client, arquivo_gemini, max_segundos=15):
    """Aguarda o PDF sair do estado PROCESSING no Gemini (geralmente 2-4s)."""
    inicio = time.time()
    atual = arquivo_gemini
    while time.time() - inicio < max_segundos:
        estado = getattr(atual, "state", None)
        nome_estado = getattr(estado, "name", str(estado or "")).upper()
        if "ACTIVE" in nome_estado or not nome_estado:
            return atual
        if "FAILED" in nome_estado:
            raise RuntimeError("Falha no processamento do arquivo PDF no servidor Gemini.")
        time.sleep(1.5)
        try:
            atual = client.files.get(name=atual.name)
        except Exception:
            break
    return atual


def _extrair_texto_pdf_local(caminho_pdf_local, max_chars=38000):
    """
    Extrai texto de um PDF localmente (pypdf/PyPDF2/fitz/pdfplumber)
    para permitir fallback rápido via Groq/OpenRouter caso o Gemini falhe.
    """
    partes = []

    try:
        from pypdf import PdfReader
        reader = PdfReader(caminho_pdf_local)
        for p in reader.pages:
            txt = (p.extract_text() or "").strip()
            if txt:
                partes.append(txt)
    except Exception:
        pass

    if not partes:
        try:
            import PyPDF2
            reader = PyPDF2.PdfReader(caminho_pdf_local)
            for p in reader.pages:
                txt = (p.extract_text() or "").strip()
                if txt:
                    partes.append(txt)
        except Exception:
            pass

    if not partes:
        try:
            import fitz  # PyMuPDF
            with fitz.open(caminho_pdf_local) as doc:
                for page in doc:
                    txt = (page.get_text() or "").strip()
                    if txt:
                        partes.append(txt)
        except Exception:
            pass

    if not partes:
        try:
            import pdfplumber
            with pdfplumber.open(caminho_pdf_local) as pdf:
                for page in pdf.pages:
                    txt = (page.extract_text() or "").strip()
                    if txt:
                        partes.append(txt)
        except Exception:
            pass

    texto_completo = "\n\n".join(partes).strip()
    if len(texto_completo) > max_chars:
        texto_completo = texto_completo[:max_chars] + "\n\n[Texto truncado por limite de tamanho do fallback]"
    return texto_completo


def _limpar_termo(texto):
    """Normaliza espaçamento e remove barras/pontuação desnecessária do termo."""
    if not texto:
        return ""
    limpo = " ".join(str(texto).replace("/", " ").replace(";", " ").split()).strip(" ,.-")
    return limpo


def _carregar_json_local(nome_arquivo):
    caminho = os.path.join(PASTA_CATALOGO_OFICIAL, nome_arquivo)
    if not os.path.exists(caminho):
        return []
    try:
        with open(caminho, "r", encoding="utf-8") as f:
            dados = json.load(f)
        return dados if isinstance(dados, list) else []
    except Exception:
        return []


def _preparar_indice_catalogo():
    """
    Carrega e normaliza o catálogo oficial UMA única vez (com cache em memória):
    1) Tenta instance/mercado.db (espelho SQLite).
    2) Complementa/fallback com instance/catalogo_oficial/*.json (CATMAT PDMs/Classes + CATSERV Classes/Itens).
    """
    global _INDICE_CATALOGO_CACHE
    if _INDICE_CATALOGO_CACHE is not None:
        return _INDICE_CATALOGO_CACHE

    from servicos.mercado import armazenamento as bd
    from servicos.mercado import catalogo

    pdms_brutos = []
    servicos_brutos = []

    try:
        if catalogo.catalogo_pronto():
            pdms_brutos = bd.catalogo_pdms() or []
            servicos_brutos = bd.catalogo_servicos() or []
    except Exception:
        pdms_brutos = []
        servicos_brutos = []

    if not pdms_brutos:
        for p in _carregar_json_local("catmat_pdms.json"):
            if p.get("statusPdm") is False:
                continue
            pdms_brutos.append({
                "codigo_pdm": p.get("codigoPdm"),
                "nome_pdm": p.get("nomePdm"),
                "codigo_classe": p.get("codigoClasse"),
                "nome_classe": p.get("nomeClasse"),
                "codigo_grupo": p.get("codigoGrupo"),
                "nome_grupo": p.get("nomeGrupo"),
            })

    if not servicos_brutos:
        itens_srv = _carregar_json_local("catserv_itens_amostra.json")
        if itens_srv:
            for s in itens_srv:
                if s.get("statusServico") is False:
                    continue
                servicos_brutos.append({
                    "codigo_servico": s.get("codigoServico"),
                    "nome_servico": s.get("nomeServico"),
                    "codigo_classe": s.get("codigoClasse"),
                    "nome_classe": s.get("nomeClasse"),
                    "nome_grupo": s.get("nomeGrupo"),
                })
        else:
            for c in _carregar_json_local("catserv_classes.json"):
                if c.get("statusGrupo") is False:
                    continue
                servicos_brutos.append({
                    "codigo_servico": c.get("codigoClasse"),
                    "nome_servico": c.get("nomeClasse"),
                    "codigo_classe": c.get("codigoClasse"),
                    "nome_classe": c.get("nomeClasse"),
                    "nome_grupo": c.get("nomeGrupo"),
                })

    if not pdms_brutos and not servicos_brutos:
        return None

    pdms = []
    for p in pdms_brutos:
        if not p.get("codigo_pdm"):
            continue
        n_nome = catalogo.normalizar(p.get("nome_pdm"))
        n_classe = catalogo.normalizar(p.get("nome_classe"))
        n_grupo = catalogo.normalizar(p.get("nome_grupo"))
        pdms.append((p, [n_nome, n_classe, n_grupo], f"{n_nome} {n_classe} {n_grupo}"))

    servicos = []
    for s in servicos_brutos:
        if not s.get("codigo_servico"):
            continue
        n_nome = catalogo.normalizar(s.get("nome_servico"))
        n_classe = catalogo.normalizar(s.get("nome_classe"))
        n_grupo = catalogo.normalizar(s.get("nome_grupo"))
        servicos.append((s, [n_nome, n_classe, n_grupo], f"{n_nome} {n_classe} {n_grupo}"))

    _INDICE_CATALOGO_CACHE = {"pdms": pdms, "servicos": servicos}
    return _INDICE_CATALOGO_CACHE


def _buscar_codigos_apoio(termo, indice_lista, tipo, limite=2):
    """Localiza códigos oficiais de apoio sem alterar o texto limpo do termo."""
    from servicos.mercado import catalogo

    tokens = catalogo.tokenizar(termo)
    if not tokens:
        return []

    termos = [(t, catalogo.radical(t)) for t in tokens]
    prefixos = [t[:4] if len(t) >= 4 else t for t in tokens]
    eh_verbo_servico = tokens[0] in catalogo.VERBOS_SERVICO

    candidatos = []
    for item, textos_norm, texto_full in indice_lista:
        if not any(pref in texto_full for pref in prefixos):
            continue

        score, cobertura, cob_principal = catalogo._pontuar(termos, textos_norm)
        if eh_verbo_servico and cob_principal < 1.0:
            continue
        if cob_principal < 1.0 and cobertura < 0.75:
            continue

        candidatos.append((score, cob_principal, len(textos_norm[0]), item))

    candidatos.sort(key=lambda x: (-x[0], -x[1], x[2]))

    resultados = []
    for _score, _cp, _tam, item in candidatos[:limite]:
        if tipo == "Material":
            resultados.append({
                "codigo": int(item["codigo_pdm"]),
                "nome": (item.get("nome_pdm") or termo).strip(),
                "classe_codigo": str(item.get("codigo_classe") or "").strip(),
            })
        else:
            resultados.append({
                "codigo": int(item["codigo_servico"]),
                "nome": (item.get("nome_servico") or termo).strip(),
                "classe_codigo": str(item.get("codigo_classe") or "").strip(),
            })
    return resultados


def _resumo_catalogo_para_prompt(cnaes_lista, indice, max_itens=18):
    """
    Extrai uma amostra curta de PDMs (CATMAT) e Serviços (CATSERV) relacionados
    aos CNAEs do cliente para servir de vocabulário oficial de apoio à IA.
    """
    if indice is None:
        return ""

    from servicos.mercado import catalogo

    if isinstance(cnaes_lista, str):
        texto_base = cnaes_lista
    else:
        texto_base = " ".join(str(c.get("descricao") or "") for c in (cnaes_lista or []))

    tokens = [t for t in catalogo.tokenizar(texto_base) if len(t) >= 4][:10]
    if not tokens:
        return ""

    termos = [(t, catalogo.radical(t)) for t in tokens]
    prefixos = [t[:4] for t in tokens]

    mat_hits = []
    vistos_m = set()
    for item, textos_norm, texto_full in indice["pdms"]:
        if not any(pref in texto_full for pref in prefixos):
            continue
        score, cob, cob_p = catalogo._pontuar(termos, textos_norm)
        if cob_p >= 0.35 or cob >= 0.4:
            nome_pdm = (item.get("nome_pdm") or "").strip()
            cls_cod = str(item.get("codigo_classe") or "").strip()
            chave = nome_pdm.lower()
            if nome_pdm and chave not in vistos_m:
                vistos_m.add(chave)
                mat_hits.append((score, f"Classe {cls_cod}: {nome_pdm}" if cls_cod else nome_pdm))

    srv_hits = []
    vistos_s = set()
    for item, textos_norm, texto_full in indice["servicos"]:
        if not any(pref in texto_full for pref in prefixos):
            continue
        score, cob, cob_p = catalogo._pontuar(termos, textos_norm)
        if cob_p >= 0.35 or cob >= 0.4:
            nome_srv = (item.get("nome_servico") or "").strip()
            cls_cod = str(item.get("codigo_classe") or "").strip()
            chave = nome_srv.lower()
            if nome_srv and chave not in vistos_s:
                vistos_s.add(chave)
                srv_hits.append((score, f"Classe {cls_cod}: {nome_srv}" if cls_cod else nome_srv))

    mat_hits.sort(key=lambda x: -x[0])
    srv_hits.sort(key=lambda x: -x[0])

    blocos = []
    if mat_hits:
        lista_m = "; ".join(x[1] for x in mat_hits[:max_itens])
        blocos.append(f"- Exemplos reais no CATMAT (Materiais): {lista_m}")
    if srv_hits:
        lista_s = "; ".join(x[1] for x in srv_hits[:max_itens])
        blocos.append(f"- Exemplos reais no CATSERV (Serviços): {lista_s}")

    if not blocos:
        return ""

    return (
        "\nREFERÊNCIA DO CATÁLOGO OFICIAL DO GOVERNO (use como guia de vocabulário, "
        "mas mantenha sempre termos limpos, curtos e sem hífens/barras quebradas):\n"
        + "\n".join(blocos)
        + "\n"
    )


def _determinar_tipo_segmento(segmento_bruto, termos_mat, termos_serv):
    """
    Garante que o segmento seja EXCLUSIVAMENTE 'Material' ou 'Serviço',
    evitando contaminação entre fornecimento de produtos e prestação de serviços.
    """
    tipo_raw = str(segmento_bruto.get("tipo") or "").strip().lower()
    if tipo_raw.startswith("mat") or "fornec" in tipo_raw or "prod" in tipo_raw:
        return "Material"
    if tipo_raw.startswith("serv") or "obra" in tipo_raw or "manut" in tipo_raw:
        return "Serviço"

    if termos_mat and not termos_serv:
        return "Material"
    if termos_serv and not termos_mat:
        return "Serviço"
    return "Material" if len(termos_mat) >= len(termos_serv) else "Serviço"


def _montar_segmento(segmento_bruto, indice):
    """
    Preserva os termos limpos gerados pela IA (do jeito que aparecem em editais),
    garante separação estrita Material vs. Serviço e anexa códigos de apoio.
    """
    nome = str(segmento_bruto.get("nome") or "Segmento").strip()
    cnaes = [str(c).strip() for c in (segmento_bruto.get("cnaes") or []) if str(c).strip()]

    termos_mat, vistos_m_txt = [], set()
    for t in (segmento_bruto.get("materiais_sugeridos") or []):
        limpo = _limpar_termo(t)
        if limpo and limpo.lower() not in vistos_m_txt:
            vistos_m_txt.add(limpo.lower())
            termos_mat.append(limpo)

    termos_serv, vistos_s_txt = [], set()
    for t in (segmento_bruto.get("servicos_sugeridos") or []):
        limpo = _limpar_termo(t)
        if limpo and limpo.lower() not in vistos_s_txt:
            vistos_s_txt.add(limpo.lower())
            termos_serv.append(limpo)

    # Trava de pureza: um segmento nunca mistura Material e Serviço
    tipo_seg = _determinar_tipo_segmento(segmento_bruto, termos_mat, termos_serv)
    if tipo_seg == "Material":
        termos_serv = []
    else:
        termos_mat = []

    codigos_pdm, vistos_pdm = [], set()
    codigos_servico, vistos_serv = [], set()

    if indice is not None:
        for termo in termos_mat:
            for item in _buscar_codigos_apoio(termo, indice["pdms"], "Material", limite=2):
                if item["codigo"] not in vistos_pdm:
                    vistos_pdm.add(item["codigo"])
                    codigos_pdm.append(item)

        for termo in termos_serv:
            for item in _buscar_codigos_apoio(termo, indice["servicos"], "Serviço", limite=2):
                if item["codigo"] not in vistos_serv:
                    vistos_serv.add(item["codigo"])
                    codigos_servico.append(item)

    return {
        "nome": nome,
        "tipo": tipo_seg,
        "cnaes": cnaes,
        "palavras_materiais": ", ".join(termos_mat),
        "codigos_pdm": codigos_pdm,
        "palavras_servicos": ", ".join(termos_serv),
        "codigos_servico": codigos_servico,
        "catalogo_validado": indice is not None,
    }


# =================================================================
# LÓGICA 2: GERAR SEGMENTOS PUROS (MATERIAL OU SERVIÇO) E TERMOS LIMPOS
# =================================================================
def gerar_segmentos_e_termos_ia(cnaes_lista):
    """
    Lê os CNAEs selecionados do cliente, consulta o catálogo oficial CATMAT/CATSERV
    como referência de apoio, separa em segmentos granulares e puros
    (exclusivamente Material OU exclusivamente Serviço) e gera termos curtos e atômicos.
    Fila gratuita: Gemini -> Groq -> OpenRouter.
    """
    if isinstance(cnaes_lista, str):
        texto_cnaes = cnaes_lista
    else:
        linhas = []
        for c in (cnaes_lista or []):
            cod = c.get("codigo_cnae") or c.get("codigo") or ""
            desc = c.get("descricao") or ""
            tipo = c.get("tipo") or "Secundário"
            linhas.append(f"- [{tipo}] {cod}: {desc}")
        texto_cnaes = "\n".join(linhas)

    indice = _preparar_indice_catalogo()
    ref_catalogo = _resumo_catalogo_para_prompt(cnaes_lista, indice)

    prompt = f"""
Você é um especialista sênior em licitações públicas brasileiras (PNCP, Compras.gov.br, Lei 14.133/2021).

Analise EXCLUSIVAMENTE os CNAEs abaixo e organize-os em SEGMENTOS DE MONITORAMENTO limpos e bem delimitados.

CNAEs selecionados da empresa:
{texto_cnaes}
{ref_catalogo}
REGRAS OBRIGATÓRIAS (SIGA RIGOROSAMENTE):
1. SEPARAÇÃO ESTRITA MATERIAL vs. SERVIÇO:
   - Todo segmento deve ter "tipo": "Material" (exclusivamente venda/fornecimento de produtos físicos) OU "tipo": "Serviço" (exclusivamente prestação de serviços, obras, manutenção, projetos ou locação).
   - NUNCA misture Material e Serviço no mesmo segmento!
   - Se o segmento for "Material", "servicos_sugeridos" DEVE ser [] (vazio).
   - Se o segmento for "Serviço", "materiais_sugeridos" DEVE ser [] (vazio).
   - Se a empresa vende E faz manutenção do mesmo equipamento (ex.: compressores), crie DOIS segmentos separados: um "Material" ("Compressores e Bombas — Fornecimento") e outro "Serviço" ("Manutenção de Compressores").

2. GRANULARIDADE (1 FRENTE ESPECÍFICA POR SEGMENTO — SEM SUPER-AGRUPAMENTO):
   - NÃO junte linhas de atuação diferentes no mesmo segmento. Crie quantos segmentos forem necessários (não existe limite de 5).
   - Exemplos obrigatórios de separação:
     * Bombas e Compressores ≠ Lubrificantes (segmentos separados).
     * Instalações Elétricas ≠ Instalações Hidráulicas (segmentos separados).
     * Construção e Reforma Predial ≠ Projetos de Engenharia (segmentos separados).
     * Materiais Elétricos ≠ Ferragens e Ferramentas (segmentos separados).
     * Pneus ≠ Baterias ≠ Peças Automotivas (segmentos separados).
   - Coloque primeiro os segmentos ligados ao CNAE Principal (se ele estiver na lista).

3. TERMOS ATÔMICOS E LIMPOS (DO JEITO QUE APARECEM EM EDITAIS DO PNCP):
   - Gere de 2 a 5 termos curtos por segmento (2 a 4 palavras por termo).
   - PROIBIDO juntar dois objetos com "e" ou "/" no mesmo termo!
     * ERRADO: "instalações elétricas e hidráulicas", "manutenção preventiva e corretiva", "bombas e compressores".
     * CERTO: "instalação elétrica", "instalação hidráulica", "manutenção predial", "compressor de ar", "bomba centrífuga".
   - PROIBIDO palavras soltas ou genéricas: "comércio", "varejista", "atacadista", "fabricação", "peças", "acessórios", "equipamentos", "produtos", "materiais", "serviços", "manutenção" (isolada), "instalação" (isolada), "reparo" (isolado), "obra" (isolada).
   - NÃO copie textos quebrados ou hifenizados errados de catálogo (ex.: nunca escreva "CONSTRU-CAO").
   - NÃO invente nichos raros que não estejam claramente nos CNAEs fornecidos.

4. Retorne EXATAMENTE um JSON puro, sem markdown, no formato:
{{
  "segmentos": [
    {{
      "nome": "Compressores e Bombas (Fornecimento)",
      "tipo": "Material",
      "cnaes": ["4669901"],
      "materiais_sugeridos": ["compressor de ar", "bomba centrífuga", "bomba de vácuo", "soprador de ar"],
      "servicos_sugeridos": []
    }},
    {{
      "nome": "Lubrificantes Industriais (Fornecimento)",
      "tipo": "Material",
      "cnaes": ["4732600"],
      "materiais_sugeridos": ["óleo lubrificante", "óleo para compressor", "graxa industrial"],
      "servicos_sugeridos": []
    }}
  ]
}}
"""

    dados_ia = None
    erros = []

    try:
        api_key = _obter_api_key()
        client = genai.Client(api_key=api_key)
        response = _gerar_conteudo_com_fallback(
            client,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1,
            ),
        )
        dados_ia = _extrair_json_texto(response.text)
    except Exception as exc_gem:
        erros.append(f"Gemini: {exc_gem}")

    if dados_ia is None:
        try:
            dados_ia = _gerar_json_via_groq(prompt, timeout=30)
        except Exception as exc_groq:
            erros.append(f"Groq: {exc_groq}")

    if dados_ia is None:
        try:
            dados_ia = _gerar_json_via_openrouter(prompt, timeout=30)
        except Exception as exc_or:
            erros.append(f"OpenRouter: {exc_or}")
            raise RuntimeError("Falha em todos os provedores de IA: " + " | ".join(erros)) from exc_or

    segmentos_brutos = dados_ia.get("segmentos") or []

    segmentos_prontos = [
        _montar_segmento(seg, indice) for seg in segmentos_brutos
    ]

    return {
        "segmentos": segmentos_prontos,
        "catalogo_validado": indice is not None,
    }


def gerar_termos_busca_ia(texto_base):
    """
    Wrapper de compatibilidade: gera os segmentos e devolve as listas
    unificadas de materiais e serviços.
    """
    resultado = gerar_segmentos_e_termos_ia(texto_base)
    materiais, servicos = [], []
    vistos_m, vistos_s = set(), set()

    for seg in resultado.get("segmentos") or []:
        for m in (seg.get("palavras_materiais") or "").split(","):
            t = m.strip()
            if t and t.lower() not in vistos_m:
                vistos_m.add(t.lower())
                materiais.append(t)
        for s in (seg.get("palavras_servicos") or "").split(","):
            t = s.strip()
            if t and t.lower() not in vistos_s:
                vistos_s.add(t.lower())
                servicos.append(t)

    return {
        "materiais": ", ".join(materiais),
        "servicos": ", ".join(servicos),
        "segmentos": resultado.get("segmentos") or [],
        "catalogo_validado": resultado.get("catalogo_validado", False),
    }


# =================================================================
# LÓGICA 1: LER E ANALISAR EDITAL (GO/NO-GO)
# =================================================================
def analisar_edital_pdf(caminho_pdf_local, perfil_cliente_texto=""):
    perfil_texto = ""
    if perfil_cliente_texto:
        perfil_texto = f"""
PERFIL DO CLIENTE PARA CONTEXTUALIZAÇÃO:
{perfil_cliente_texto}
IMPORTANTE: O perfil acima serve apenas para contextualizar a análise.
NÃO utilize o perfil para emitir uma decisão GO/NO-GO.
"""

    prompt = f"""
Você é um Consultor de Licitações Sênior, especialista em Lei 14.133/2021.
Sua missão é realizar uma EXTRAÇÃO TÉCNICA E ESTRUTURADA do Edital em anexo.

{perfil_texto}

REGRAS:
1. Não invente informações. Utilize exclusivamente o documento.
2. Retorne "Não localizado no edital" quando não achar a informação.
3. Preserve valores, quantitativos e prazos originais.
4. Retorne EXATAMENTE UM JSON PURO, sem markdown (```json), contendo TODAS as chaves da estrutura abaixo.

ESTRUTURA JSON:
{{
  "identificacao": {{"orgao_entidade": "", "unidade_compradora": "", "numero_licitacao": "", "numero_processo": "", "modalidade": "", "tipo_contratacao": "", "modo_disputa": "", "registro_preco": "", "amparo_legal": "", "localidade": "", "data_publicacao": "", "data_sessao": ""}},
  "objeto": {{"ramo_e_tipo": "", "resumo_objeto": "", "descricao_detalhada": "", "tipo_fornecimento": "", "servico_continuado": "", "vigencia_contratual": ""}},
  "valores_e_quantidades": {{"valor_estimado_global": "", "valor_maximo": "", "quantidade_total": "", "unidades_medida": "", "valores_unitarios": "", "quantidades_por_item": ""}},
  "prazos": {{"prazo_entrega": "", "prazo_execucao": "", "prazo_inicio": "", "vigencia": "", "prazo_validade_proposta": "", "outros_prazos_relevantes": ""}},
  "local_execucao": {{"municipio": "", "uf": "", "endereco": "", "regiao": "", "exige_presenca_local": "", "exige_estabelecimento_local": "", "distancia_ou_raio": "", "condicoes_deslocamento": ""}},
  "habilitacao_tecnica": {{"exige_qualificacao_tecnica": "", "atestados_exigidos": [], "quantitativos_minimos": [], "percentuais_minimos": [], "objetos_dos_atestados": [], "unidades_medida": [], "registro_profissional": "", "conselho_profissional": "", "cat_art_rrt": "", "certificacoes": [], "licencas": [], "responsavel_tecnico": "", "equipe_minima": "", "outras_exigencias": []}},
  "habilitacao_economico_financeira": {{"exige_qualificacao_economica": "", "balanco_patrimonial": "", "balanco_abertura": "", "liquidez_corrente": "", "liquidez_geral": "", "solvencia_geral": "", "patrimonio_liquido": "", "capital_social": "", "capital_circulante": "", "garantia_proposta": "", "garantia_contratual": "", "percentual_garantia": "", "outras_exigencias": []}},
  "habilitacao_fiscal_social_trabalhista": {{"certidao_federal": "", "certidao_estadual": "", "certidao_municipal": "", "fgts": "", "trabalhista": "", "outras_certidoes": [], "outras_exigencias": []}},
  "compatibilidade_atividade": {{"exige_cnae": "", "exige_objeto_social": "", "atividade_economica_exigida": "", "compatibilidade_empresarial_mencionada": "", "outras_restricoes_atividade": []}},
  "operacao_e_capacidade": {{"quantidade_profissionais": "", "equipamentos_exigidos": [], "veiculos_exigidos": [], "estrutura_fisica": "", "capacidade_minima": "", "volume_operacional": "", "frequencia_servicos": "", "jornada_atendimento": "", "plantao": "", "outros_requisitos_operacionais": []}},
  "amostras_e_demonstracoes": {{"exige_amostra": "", "momento_apresentacao": "", "prazo": "", "criterios_aprovacao": "", "prova_conceito": "", "demonstracao": "", "consequencia_reprovacao": ""}},
  "marcas_e_modelos": {{"exige_marca": "", "marca_referencia": "", "aceita_similar": "", "criterios_equivalencia": "", "justificativa_marca": ""}},
  "precificacao": {{"impacto_precificacao": "", "custos_obrigatorios": [], "custos_operacionais": [], "custos_logisticos": [], "custos_equipamentos": [], "custos_mao_obra": [], "tributos_mencionados": [], "reajuste": "", "repactuacao": "", "indice_reajuste": "", "outros_fatores": []}},
  "pagamento": {{"prazo_pagamento": "", "condicoes_pagamento": "", "medicao": "", "aceite": "", "retencoes": "", "documentacao_pagamento": "", "outras_condicoes": []}},
  "riscos_e_restricoes": {{"clausulas_relevantes": [], "possiveis_restricoes": [], "riscos_operacionais": [], "riscos_financeiros": [], "riscos_documentais": [], "riscos_contratuais": [], "pontos_atencao": []}},
  "dados_para_matriz_gonogo": {{"requisitos_eliminatorios_identificados": [], "requisitos_quantificaveis": [], "requisitos_documentais": [], "requisitos_tecnicos": [], "requisitos_economicos": [], "requisitos_operacionais": [], "requisitos_geograficos": [], "requisitos_cnae": [], "informacoes_necessarias_para_decisao": []}},
  "observacoes": {{"informacoes_nao_localizadas": [], "documentos_analisados": [], "limitacoes_da_analise": []}}
}}
"""

    erros = []
    client = None
    arquivo_gemini = None

    # 1) Tentativa principal: Gemini (leitura nativa do PDF)
    try:
        api_key = _obter_api_key()
        client = genai.Client(api_key=api_key)
        arquivo_gemini = client.files.upload(file=caminho_pdf_local)
        arquivo_gemini = _aguardar_arquivo_gemini(client, arquivo_gemini)

        config = types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.1,
            max_output_tokens=8192,
        )

        response = _gerar_conteudo_com_fallback(
            client,
            contents=[arquivo_gemini, prompt],
            config=config,
        )

        return _normalizar_resultado_edital(_extrair_json_texto(response.text))
    except Exception as exc_gem:
        erros.append(f"Gemini: {exc_gem}")
    finally:
        if client and arquivo_gemini:
            try:
                client.files.delete(name=arquivo_gemini.name)
            except Exception:
                pass

    # 2) Fallback via texto extraído do PDF -> Groq -> OpenRouter
    texto_pdf = _extrair_texto_pdf_local(caminho_pdf_local, max_chars=38000)
    if texto_pdf:
        prompt_com_texto = (
            f"{prompt}\n\n"
            f"TEXTO EXTRAÍDO DO EDITAL:\n"
            f"\"\"\"\n{texto_pdf}\n\"\"\""
        )
        try:
            return _normalizar_resultado_edital(_gerar_json_via_groq(prompt_com_texto, timeout=30))
        except Exception as exc_groq:
            erros.append(f"Groq: {exc_groq}")

        try:
            return _normalizar_resultado_edital(_gerar_json_via_openrouter(prompt_com_texto, timeout=30))
        except Exception as exc_or:
            erros.append(f"OpenRouter: {exc_or}")
    else:
        erros.append("Fallback textual indisponível (instale pypdf no requirements.txt).")

    erro_final = " | ".join(erros)
    fallback_erro = _schema_edital_padrao(valor_texto="-")
    fallback_erro["identificacao"]["orgao_entidade"] = "Erro ao ler edital"
    fallback_erro["objeto"]["resumo_objeto"] = f"Falha técnica: {erro_final}"
    fallback_erro["riscos_e_restricoes"]["clausulas_relevantes"] = ["Erro ao processar arquivo."]
    fallback_erro["observacoes"]["limitacoes_da_analise"] = [f"Erro técnico: {erro_final}"]
    return fallback_erro