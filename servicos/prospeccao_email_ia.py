# -*- coding: utf-8 -*-
"""
Motor de Triagem Rápida, Validação MX e Geração de E-mails Consultivos (Sniper B2B).

Modo direto (sem IA na redação de rascunhos, sem leitura de site, sem cruzamento PNCP e sem menção a CNAE):
- Triagem em lote instantânea e sem consumo de tokens.
- Evita erros de CNAE divergente ou menções indevidas a dados de mercado.
- Varia automaticamente entre 5 ângulos consultivos (AIDA leve).
- Mantém fila gratuita (Gemini -> Groq -> OpenRouter) apenas para classificar respostas IMAP.
"""

import collections
import hashlib
import json
import os
import re
import socket
import subprocess
import time
import unicodedata

import requests

try:
    from flask import current_app
except Exception:
    current_app = None

try:
    from google import genai
    from google.genai import types
except Exception:
    genai = None
    types = None

try:
    import dns.resolver  # opcional (dnspython)
except Exception:
    dns = None


DOMINIOS_GENERICOS = {
    "gmail.com",
    "googlemail.com",
    "hotmail.com",
    "hotmail.com.br",
    "outlook.com",
    "outlook.com.br",
    "live.com",
    "msn.com",
    "yahoo.com",
    "yahoo.com.br",
    "uol.com.br",
    "bol.com.br",
    "terra.com.br",
    "ig.com.br",
    "icloud.com",
    "me.com",
    "globo.com",
    "globomail.com",
    "r7.com",
    "zipmail.com.br",
    "oi.com.br",
    "veloxmail.com.br",
    "pop.com.br",
    "protonmail.com",
    "proton.me",
}

TERMOS_CONTABILIDADE = (
    "contabil",
    "contador",
    "contabilidade",
    "contab",
    "escritorio",
    "fiscal",
    "tribut",
    "assessoria",
    "legalizacao",
    "societario",
    "dp@",
    "rh@",
    "folha@",
    "imposto",
    "declaracao",
    "certificado",
)

MODELOS_GEMINI = [
    "gemini-3.8-flash",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
]

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODELO_PADRAO = "openai/gpt-oss-120b"

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_MODELO_PADRAO = "openrouter/free"

_CACHE_MX = {}
_CACHE_MX_TTL = 3600 * 12  # 12 horas

ANGULOS_AIDA = [
    {
        "nome": "Oportunidade local pouco explorada",
        "diretriz": (
            "Foque em como muitas empresas locais já têm estrutura pronta para atender órgãos públicos, "
            "mas acabam nem entrando nesse radar por achar complexo demais."
        ),
    },
    {
        "nome": "Previsibilidade de caixa",
        "diretriz": (
            "Foque em como vendas para o governo ajudam a equilibrar a oscilação do mercado privado "
            "com contratos recorrentes e planejamento de receita."
        ),
    },
    {
        "nome": "Quebra do mito da burocracia",
        "diretriz": (
            "Foque em desmistificar a ideia de que licitação é só para empresas gigantes ou burocrática "
            "demais, mostrando que com método dá para disputar sem travar a operação."
        ),
    },
    {
        "nome": "Novo canal de vendas B2G",
        "diretriz": (
            "Foque no fato de que o poder público compra praticamente tudo via licitação e que isso "
            "pode funcionar como um canal paralelo de vendas para a empresa."
        ),
    },
    {
        "nome": "Avaliação prática de aderência",
        "diretriz": (
            "Foque em uma abordagem direta de consultor que mapeia empresas da região com perfil "
            "para vendas públicas e quer entender se esse canal faz sentido no momento atual deles."
        ),
    },
]


# =============================================================================
# 1. UTILITÁRIOS DE TEXTO, FORMATAÇÃO E CONFIGURAÇÃO DE IA
# =============================================================================

def _normalizar_ascii(texto):
    if not texto:
        return ""
    norm = unicodedata.normalize("NFKD", str(texto))
    sem_acento = "".join(ch for ch in norm if not unicodedata.combining(ch))
    return " ".join(sem_acento.upper().split())


def _formatar_brl(valor):
    try:
        v = float(valor or 0)
    except (TypeError, ValueError):
        v = 0.0
    if v >= 1_000_000:
        return f"R$ {v / 1_000_000:,.2f} milhões".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _formatar_cnpj(cnpj):
    dig = re.sub(r"\D", "", str(cnpj or ""))
    if len(dig) == 14:
        return f"{dig[:2]}.{dig[2:5]}.{dig[5:8]}/{dig[8:12]}-{dig[12:]}"
    return dig


def _escolher_indice_angulo(empresa_dict, indice_lote=None):
    if indice_lote is not None:
        return int(indice_lote) % len(ANGULOS_AIDA)
    chave = str(empresa_dict.get("cnpj") or empresa_dict.get("id") or empresa_dict.get("razao_social") or "0")
    digest = hashlib.md5(chave.encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % len(ANGULOS_AIDA)


def _obter_chave_config(nome_chave, padrao=""):
    if current_app is not None:
        try:
            val = current_app.config.get(nome_chave)
            if val:
                return str(val).strip()
        except Exception:
            pass
    env_val = os.environ.get(nome_chave)
    if env_val:
        return str(env_val).strip()
    try:
        from config import Config
        cfg_val = getattr(Config, nome_chave, "")
        if cfg_val:
            return str(cfg_val).strip()
    except Exception:
        pass
    return padrao


def _extrair_json_texto(texto):
    bruto = (texto or "").strip()
    if not bruto:
        raise ValueError("Resposta vazia da IA.")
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
    ini = sem_cerca.find("{")
    fim = sem_cerca.rfind("}")
    if ini != -1 and fim != -1 and fim > ini:
        return json.loads(sem_cerca[ini : fim + 1])
    raise ValueError("JSON inválido na resposta da IA.")


def chamar_ia_json(prompt_texto, system_instruction="", temperatura=0.65):
    """Chama Gemini -> Groq -> OpenRouter devolvendo dict JSON."""
    api_key = _obter_chave_config("GEMINI_API_KEY")
    ultimo_erro = None

    # 1) Gemini
    if genai is not None and api_key and api_key != "COLE_SUA_CHAVE_AIZA_AQUI":
        client = genai.Client(api_key=api_key)
        cfg = types.GenerateContentConfig(
            temperature=temperatura,
            response_mime_type="application/json",
            system_instruction=system_instruction or None,
        )
        for modelo in MODELOS_GEMINI:
            for tentativa in range(2):
                try:
                    resp = client.models.generate_content(
                        model=modelo,
                        contents=prompt_texto,
                        config=cfg,
                    )
                    texto = getattr(resp, "text", "") or ""
                    return _extrair_json_texto(texto)
                except Exception as exc:
                    ultimo_erro = exc
                    msg = str(exc).upper()
                    if "404" in msg or "NOT_FOUND" in msg or "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                        break
                    if ("503" in msg or "OVERLOADED" in msg or "UNAVAILABLE" in msg) and tentativa == 0:
                        time.sleep(1.0)
                        continue
                    break

    # 2) Groq (fallback gratuito e rápido)
    groq_key = _obter_chave_config("GROQ_API_KEY")
    groq_model = _obter_chave_config("GROQ_MODEL", GROQ_MODELO_PADRAO)
    if groq_key:
        try:
            headers = {
                "Authorization": f"Bearer {groq_key}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": groq_model,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            system_instruction
                            or "Responda exclusivamente em JSON puro e válido, sem markdown."
                        ),
                    },
                    {"role": "user", "content": prompt_texto},
                ],
                "temperature": temperatura,
            }
            resp = requests.post(GROQ_URL, headers=headers, json=payload, timeout=35)
            if resp.status_code == 200:
                dados = resp.json()
                escolhas = dados.get("choices") or []
                if escolhas:
                    msg_content = (escolhas[0].get("message") or {}).get("content") or ""
                    return _extrair_json_texto(msg_content)
            ultimo_erro = RuntimeError(f"Groq HTTP {resp.status_code}")
        except Exception as exc_groq:
            ultimo_erro = exc_groq

    # 3) OpenRouter (segundo fallback gratuito)
    or_key = _obter_chave_config("OPENROUTER_API_KEY")
    or_model = _obter_chave_config("OPENROUTER_MODEL", OPENROUTER_MODELO_PADRAO)
    if or_key and or_key != "COLE_SUA_CHAVE_OPENROUTER_AQUI":
        headers = {
            "Authorization": f"Bearer {or_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://palmeiralicita.com.br",
            "X-Title": "Palmeira Licita CRM",
        }
        payload = {
            "model": or_model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        system_instruction
                        or "Responda exclusivamente em JSON puro e válido, sem markdown."
                    ),
                },
                {"role": "user", "content": prompt_texto},
            ],
            "temperature": temperatura,
        }
        resp = requests.post(OPENROUTER_URL, headers=headers, json=payload, timeout=35)
        if resp.status_code == 200:
            dados = resp.json()
            escolhas = dados.get("choices") or []
            if escolhas:
                msg_content = (escolhas[0].get("message") or {}).get("content") or ""
                if isinstance(msg_content, list):
                    msg_content = "".join(
                        p.get("text", "") if isinstance(p, dict) else str(p)
                        for p in msg_content
                    )
                return _extrair_json_texto(msg_content)
        ultimo_erro = RuntimeError(f"OpenRouter HTTP {resp.status_code}")

    raise RuntimeError(f"Indisponibilidade na chamada de IA: {ultimo_erro}")


# =============================================================================
# 2. CLASSIFICADOR DE E-MAIL, DETECTOR DE CONTABILIDADE E SÓCIOS
# =============================================================================

def limpar_email(email_raw):
    s = str(email_raw or "").strip().lower()
    if not s or "@" not in s or " " in s or len(s) < 6:
        return ""
    partes = s.split("@")
    if len(partes) != 2 or "." not in partes[1]:
        return ""
    return s


def extrair_primeiro_nome_socio(socios_qsa):
    """Extrai o primeiro nome do sócio principal a partir do campo socios_qsa."""
    bruto = str(socios_qsa or "").strip()
    if not bruto:
        return ""

    nomes = []
    if bruto.startswith("[") or bruto.startswith("{"):
        try:
            obj = json.loads(bruto)
            if isinstance(obj, list):
                for item in obj:
                    if isinstance(item, dict):
                        n = item.get("nome_socio") or item.get("nome") or ""
                        if n:
                            nomes.append(str(n))
                    elif isinstance(item, str):
                        nomes.append(item)
            elif isinstance(obj, dict):
                n = obj.get("nome_socio") or obj.get("nome") or ""
                if n:
                    nomes.append(str(n))
        except Exception:
            pass

    if not nomes:
        for pedaco in re.split(r"[;\n|]+", bruto):
            pedaco = re.sub(r"\(.*?\)", "", pedaco).strip()
            pedaco = re.sub(
                r"^(SOCIO|ADMINISTRADOR|TITULAR|PRESIDENTE)\s*[:-]\s*",
                "",
                pedaco,
                flags=re.IGNORECASE,
            ).strip()
            if len(pedaco) >= 3:
                nomes.append(pedaco)

    if not nomes:
        return ""

    primeiro_completo = nomes[0].strip()
    if re.search(
        r"\b(LTDA|EIRELI|S/A|S\.A\.|PARTICIPACOES|HOLDING|EMPREENDIMENTOS)\b",
        primeiro_completo.upper(),
    ):
        if len(nomes) > 1:
            primeiro_completo = nomes[1].strip()
        else:
            return ""

    tokens = [t for t in re.split(r"\s+", primeiro_completo) if len(t) >= 2]
    if not tokens:
        return ""
    return tokens[0].capitalize()


def carregar_frequencia_emails(db):
    rows = db.execute(
        """
        SELECT email_complementar, email_receita
        FROM empresas_es_prospeccao
        WHERE TRIM(COALESCE(email_complementar, '')) != ''
           OR TRIM(COALESCE(email_receita, '')) != ''
        """
    ).fetchall()
    freq = collections.Counter()
    for r in rows:
        em = limpar_email(r["email_complementar"] or r["email_receita"])
        if em:
            freq[em] += 1
    return freq


def classificar_email_empresa(email_raw, freq_emails=None, socios_qsa=""):
    em = limpar_email(email_raw)
    if not em:
        return {
            "email": "",
            "tipo": "invalido",
            "motivo": "E-mail vazio ou malformado",
            "dominio": "",
            "bate_socio": False,
        }

    usuario, dominio = em.split("@", 1)

    if freq_emails and freq_emails.get(em, 0) >= 3:
        return {
            "email": em,
            "tipo": "contabilidade",
            "motivo": f"Repetido em {freq_emails[em]} CNPJs na base (provável contabilidade)",
            "dominio": dominio,
            "bate_socio": False,
        }

    for termo in TERMOS_CONTABILIDADE:
        if termo in em:
            return {
                "email": em,
                "tipo": "contabilidade",
                "motivo": f"Contém termo contábil ('{termo}')",
                "dominio": dominio,
                "bate_socio": False,
            }

    if dominio in DOMINIOS_GENERICOS:
        primeiro_socio = _normalizar_ascii(extrair_primeiro_nome_socio(socios_qsa)).lower()
        bate = bool(
            primeiro_socio
            and len(primeiro_socio) >= 4
            and primeiro_socio in _normalizar_ascii(usuario).lower()
        )
        return {
            "email": em,
            "tipo": "generico",
            "motivo": "E-mail genérico com nome do sócio" if bate else "E-mail genérico",
            "dominio": dominio,
            "bate_socio": bate,
        }

    return {
        "email": em,
        "tipo": "corporativo",
        "motivo": "Domínio corporativo próprio",
        "dominio": dominio,
        "bate_socio": False,
    }


# =============================================================================
# 3. VALIDAÇÃO TÉCNICA DNS/MX (BLINDADA CONTRA ENCODING NO WINDOWS)
# =============================================================================

def validar_dominio_mx(dominio):
    dom = str(dominio or "").strip().lower()
    if not dom or "." not in dom:
        return False, "Domínio inválido"

    if dom in DOMINIOS_GENERICOS:
        return True, "Provedor conhecido"

    agora = time.time()
    cached = _CACHE_MX.get(dom)
    if cached and (agora - cached[2]) < _CACHE_MX_TTL:
        return cached[0], cached[1]

    valido = False
    detalhe = "Sem registro MX"

    if dns is not None:
        try:
            respostas = dns.resolver.resolve(dom, "MX", lifetime=3.0)
            if respostas:
                valido = True
                detalhe = f"MX ativo ({str(respostas[0].exchange).rstrip('.')})"
        except Exception:
            valido = False

    if not valido and dns is None:
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                ["nslookup", "-type=mx", dom],
                capture_output=True,
                timeout=3,
                creationflags=flags,
            )
            saida = (
                (proc.stdout or b"").decode("latin-1", errors="replace")
                + "\n"
                + (proc.stderr or b"").decode("latin-1", errors="replace")
            )
            if "mail exchanger" in saida.lower() or "mx preference" in saida.lower():
                valido = True
                detalhe = "MX ativo (nslookup)"
        except Exception:
            pass

    if not valido:
        try:
            socket.setdefaulttimeout(2.5)
            infos = socket.getaddrinfo(dom, 25)
            if infos:
                valido = True
                detalhe = "Domínio resolve DNS (registro A)"
        except Exception:
            valido = False
            detalhe = "Domínio não resolve DNS/MX"

    _CACHE_MX[dom] = (valido, detalhe, agora)
    return valido, detalhe


# =============================================================================
# 4. GERADOR DE CADÊNCIA CONSULTIVA COM 5 VARIAÇÕES REAIS (SEM IA / SEM CNAE / SEM PNCP)
# =============================================================================

def _montar_cadencia_fallback(nome_socio, nome_empresa, municipio="", angulo_idx=0):
    saudacao = f"Oi, {nome_socio}," if nome_socio else f"Olá, equipe da {nome_empresa},"
    cidade_txt = f" em {municipio}" if municipio else " no Espírito Santo"
    rodape_lgpd = 'Caso não faça sentido para a empresa, basta responder "não" que removo o contato da lista.'

    variacoes = [
        {
            "assunto_t1": f"Canal de vendas públicas para a {nome_empresa[:30]}",
            "corpo_t1": (
                f"{saudacao}\n\n"
                f"Muita empresa{cidade_txt} já tem operação sólida para atender órgãos públicos e nem entra "
                f"nesse radar por achar que licitação é complicada demais.\n\n"
                f"Olhando o perfil da {nome_empresa}, vale avaliar se existe espaço nesse canal sem bagunçar "
                f"o que vocês já rodam hoje.\n\n"
                f"Faz sentido eu te mandar um panorama rápido de como funciona por aqui?\n\n"
                f"{rodape_lgpd}"
            ),
            "corpo_t2": (
                f"{saudacao}\n\n"
                f"Subindo esta mensagem caso tenha passado batido na correria da semana. "
                f"Se quiser ver de forma direta como funciona a entrada da {nome_empresa} em licitações, me avise por aqui."
            ),
            "corpo_t3": (
                f"{saudacao}\n\n"
                f"Encerrando por aqui para não tomar seu tempo. "
                f"Quando quiser olhar vendas para o governo como um canal extra para a {nome_empresa}, fico à disposição."
            ),
        },
        {
            "assunto_t1": f"Previsibilidade de receita — {nome_empresa[:30]}",
            "corpo_t1": (
                f"{saudacao}\n\n"
                f"Quando o mercado privado oscila, ter contratos públicos recorrentes ajuda bastante a dar "
                f"previsibilidade ao caixa.\n\n"
                f"A {nome_empresa} tem um perfil que conversa bem com esse tipo de demanda{cidade_txt}, "
                f"e hoje o processo está bem mais acessível do que parece.\n\n"
                f"Topa uma conversa rápida de 10 minutos para eu te mostrar onde esse canal costuma travar e como destravar?\n\n"
                f"{rodape_lgpd}"
            ),
            "corpo_t2": (
                f"{saudacao}\n\n"
                f"Passando só para confirmar se você chegou a ver minha mensagem anterior sobre contratos públicos "
                f"como fonte complementar de receita para a {nome_empresa}."
            ),
            "corpo_t3": (
                f"{saudacao}\n\n"
                f"Vou encerrar os contatos por aqui para não incomodar. "
                f"Se lá na frente fizer sentido explorar compras governamentais, é só responder este e-mail."
            ),
        },
        {
            "assunto_t1": f"Licitações sem burocracia excessiva ({nome_empresa[:24]})",
            "corpo_t1": (
                f"{saudacao}\n\n"
                f"A maior barreira que vejo em empresas{cidade_txt} não é preço nem entrega — é achar que "
                f"vender para o governo exige uma equipe inteira só para papelada.\n\n"
                f"Com a preparação certa, a {nome_empresa} consegue disputar editais com segurança sem perder o foco no cliente privado.\n\n"
                f"Posso te explicar em poucas linhas como avaliamos se vale a pena para vocês?\n\n"
                f"{rodape_lgpd}"
            ),
            "corpo_t2": (
                f"{saudacao}\n\n"
                f"Reenviando rapidinho: se tiver curiosidade em entender como participar de licitações sem travar "
                f"a rotina da {nome_empresa}, me dê um retorno curto por aqui."
            ),
            "corpo_t3": (
                f"{saudacao}\n\n"
                f"Agradeço a atenção até aqui e não vou mais insistir. "
                f"Caso a {nome_empresa} decida avaliar esse canal no futuro, estarei por aqui."
            ),
        },
        {
            "assunto_t1": f"Compras governamentais{cidade_txt} — {nome_empresa[:24]}",
            "corpo_t1": (
                f"{saudacao}\n\n"
                f"O poder público precisa comprar praticamente tudo por meio de licitações, e grande parte das "
                f"empresas locais acaba deixando esse mercado nas mãos de poucos concorrentes.\n\n"
                f"Queria entender se a {nome_empresa} já olhou para esse canal ou se hoje vocês focam 100% no setor privado.\n\n"
                f"Se fizer sentido, podemos bater um papo rápido de 10 minutos sobre como começar com o pé direito.\n\n"
                f"{rodape_lgpd}"
            ),
            "corpo_t2": (
                f"{saudacao}\n\n"
                f"Só retomando o fio da meada: a {nome_empresa} já chegou a testar vendas para órgãos públicos "
                f"ou ainda não entrou nesse radar?"
            ),
            "corpo_t3": (
                f"{saudacao}\n\n"
                f"Fechando o contato por aqui para respeitar sua agenda. "
                f"Se algum dia quiser mapear o potencial de vendas públicas para a {nome_empresa}, conte comigo."
            ),
        },
        {
            "assunto_t1": f"Ideia rápida para a {nome_empresa[:32]}",
            "corpo_t1": (
                f"{saudacao}\n\n"
                f"Estava mapeando empresas{cidade_txt} com potencial para entrar em compras governamentais "
                f"e o nome da {nome_empresa} chamou atenção.\n\n"
                f"A maioria dos empresários com quem converso só precisa entender o caminho das pedras "
                f"antes de decidir se vale disputar.\n\n"
                f"Você consegue me dizer se faz sentido trocarmos uma ideia rápida sobre isso esta semana?\n\n"
                f"{rodape_lgpd}"
            ),
            "corpo_t2": (
                f"{saudacao}\n\n"
                f"Subindo rapidinho caso tenha ficado perdido na caixa de entrada. "
                f"Se fizer sentido conversarmos 10 minutos sobre vendas para o governo, me avise o melhor horário."
            ),
            "corpo_t3": (
                f"{saudacao}\n\n"
                f"Encerrando por aqui para não tomar mais o seu tempo. "
                f"Fico à disposição se a {nome_empresa} quiser retomar esse assunto mais adiante."
            ),
        },
    ]

    return variacoes[int(angulo_idx) % len(variacoes)]


def gerar_cadencia_emails(
    empresa_dict,
    analise_ia=None,
    dados_pncp=None,
    nome_socio="",
    nome_remetente="Palmeira Licita",
    indice_lote=None,
    usar_ia=False,
):
    """
    Gera Assunto + 3 Toques em texto puro usando AIDA leve com variação real de 5 ângulos.
    Por padrão (usar_ia=False), gera instantaneamente sem chamar IA, sem mencionar CNAE
    e sem citar dados/valores de mercado.
    """
    nome_empresa = (empresa_dict.get("nome_fantasia") or empresa_dict.get("razao_social") or "sua empresa").strip()
    municipio = (empresa_dict.get("municipio") or "").strip().title()
    angulo_idx = _escolher_indice_angulo(empresa_dict, indice_lote=indice_lote)

    if not usar_ia:
        return _montar_cadencia_fallback(nome_socio, nome_empresa, municipio, angulo_idx=angulo_idx)

    angulo = ANGULOS_AIDA[angulo_idx]
    prompt = f"""
Escreva uma cadência de 3 e-mails B2B em português do Brasil para prospecção consultiva da {nome_remetente} (assessoria em licitações públicas).

DESTINATÁRIO:
- Primeiro nome do sócio (se houver): {nome_socio or "(não informado — use 'Olá, equipe da ...')"}
- Empresa: {nome_empresa}
- Cidade: {municipio or "Espírito Santo"}

ÂNGULO OBRIGATÓRIO DESTE E-MAIL (para não repetir textos entre empresas):
- Tema: {angulo['nome']}
- Diretriz: {angulo['diretriz']}

ESTRUTURA (AIDA LEVE, TOM HUMANO E NATURAL):
- Atenção: abra de forma original seguindo o ângulo acima (sem clichês de telemarketing).
- Interesse/Desejo: mostre o benefício prático de forma realista, sem promessas exageradas.
- Ação: termine o Toque 1 com um convite leve e de baixa fricção (sem soar como cobrança ou desafio).

REGRAS RÍGIDAS:
1. PROIBIDO mencionar CNAE, atividade cadastral, código ou ramo específico da empresa.
2. PROIBIDO citar valores em reais, quantidade de licitações, órgãos específicos ou resumo de mercado.
3. TEXTO PURO: zero HTML, zero emojis, zero markdown, zero links.
4. Toque 1: 4 a 6 linhas curtas + no final a linha discreta de LGPD:
   Caso não faça sentido para a empresa, basta responder "não" que removo o contato da lista.
5. Toque 2 (4 dias úteis depois, mesma thread): 2 a 3 linhas curtas e educadas.
6. Toque 3 (9 dias úteis depois, mesma thread): 2 a 3 linhas curtas encerrando com elegância.
7. NÃO coloque assinatura no final dos textos (não escreva "Palmeira Licita", "Abraço" ou "Atenciosamente" no fim), pois o e-mail já tem assinatura automática configurada.
8. Assunto do Toque 1: curto (até 50 caracteres), natural, sem cara de spam.

Retorne EXCLUSIVAMENTE este JSON:
{{
  "assunto_t1": "...",
  "corpo_t1": "...",
  "corpo_t2": "...",
  "corpo_t3": "..."
}}
"""
    try:
        res = chamar_ia_json(prompt, temperatura=0.7)
        assunto = str(res.get("assunto_t1") or "").strip()
        t1 = str(res.get("corpo_t1") or "").strip()
        t2 = str(res.get("corpo_t2") or "").strip()
        t3 = str(res.get("corpo_t3") or "").strip()
        if assunto and t1 and t2 and t3:
            return {"assunto_t1": assunto[:120], "corpo_t1": t1, "corpo_t2": t2, "corpo_t3": t3}
    except Exception:
        pass

    return _montar_cadencia_fallback(nome_socio, nome_empresa, municipio, angulo_idx=angulo_idx)


# =============================================================================
# 5. COMPATIBILIDADE DE FUNÇÕES AUXILIARES
# =============================================================================

def consultar_dados_reais_pncp_es(palavras_busca, root_path=None, uf="ES"):
    return {
        "tem_dados_reais": False,
        "uf": uf,
        "termos_usados": [],
        "total_valor_homologado": 0.0,
        "total_valor_fmt": "R$ 0,00",
        "total_itens": 0,
        "total_licitacoes": 0,
        "total_orgaos": 0,
        "periodo_inicio": "",
        "periodo_fim": "",
        "top_orgaos": [],
        "amostra_itens": [],
    }


def montar_resumo_pncp_1_pagina(nome_socio, nome_empresa, produto_real, dados_pncp, nome_remetente="Palmeira Licita"):
    saudacao = f"Olá, {nome_socio}," if nome_socio else f"Olá, equipe da {nome_empresa},"
    return (
        f"{saudacao}\n\n"
        f"Obrigado pelo retorno! Podemos agendar uma conversa rápida de 15 minutos "
        f"para eu entender o que a {nome_empresa} fornece e te mostrar como participar "
        f"das licitações públicas no Espírito Santo com segurança.\n\n"
        f"Qual dia e horário ficam melhores para você esta semana?"
    )


# =============================================================================
# 6. CLASSIFICADOR DE RESPOSTAS RECEBIDAS VIA IMAP
# =============================================================================

def classificar_resposta_email(corpo_resposta, remetente="", assunto="", empresa_dict=None, dados_pncp=None, nome_remetente="Palmeira Licita"):
    texto = str(corpo_resposta or "").strip()
    rem_low = str(remetente or "").lower()
    ass_low = str(assunto or "").lower()

    sinais_bounce = (
        "mailer-daemon",
        "postmaster@",
        "delivery status notification",
        "undelivered mail",
        "mail delivery failed",
        "address not found",
        "user unknown",
        "mailbox unavailable",
        "550 5.1.1",
    )
    if any(s in rem_low or s in ass_low or s in texto.lower()[:400] for s in sinais_bounce):
        return {
            "classificacao": "Bounce",
            "justificativa": "Retorno automático de erro de entrega (Mailer-Daemon / caixa inexistente).",
            "rascunho_resposta": "",
            "novo_contato_email": "",
            "novo_contato_nome": "",
        }

    texto_norm = _normalizar_ascii(texto)
    if len(texto_norm) <= 80 and any(
        p in texto_norm
        for p in ("NAO TENHO INTERESSE", "REMOVER", "DESCADASTRAR", "TIRAR DA LISTA", "NAO QUERO", "NAO MANDE")
    ):
        return {
            "classificacao": "OptOut",
            "justificativa": "Solicitação direta de descadastro ou desinteresse.",
            "rascunho_resposta": "",
            "novo_contato_email": "",
            "novo_contato_nome": "",
        }

    nome_emp = (empresa_dict or {}).get("nome_fantasia") or (empresa_dict or {}).get("razao_social") or "a empresa"
    prompt = f"""
Classifique a resposta de e-mail recebida de um prospect B2B da consultoria {nome_remetente} (assessoria em licitações públicas).

EMPRESA: {nome_emp}
REMETENTE: {remetente}
ASSUNTO: {assunto}
CORPO DA RESPOSTA:
\"\"\"
{texto[:2500]}
\"\"\"

CATEGORIAS PERMITIDAS: "Interesse" | "Duvida" | "Indicacao" | "OptOut" | "Bounce" | "Outros"

Retorne EXCLUSIVAMENTE este JSON:
{{
  "classificacao": "Interesse | Duvida | Indicacao | OptOut | Bounce | Outros",
  "justificativa": "1 frase objetiva",
  "rascunho_resposta": "texto puro curto sem assinatura no final",
  "novo_contato_email": "email@extraido.com ou vazio",
  "novo_contato_nome": "nome extraído ou vazio"
}}
"""
    try:
        res = chamar_ia_json(prompt, temperatura=0.15)
        cls = str(res.get("classificacao") or "Outros").strip()
        if cls not in ("Interesse", "Duvida", "Indicacao", "OptOut", "Bounce", "Outros"):
            cls = "Outros"
        novo_em = limpar_email(res.get("novo_contato_email"))
        return {
            "classificacao": cls,
            "justificativa": str(res.get("justificativa") or "").strip()[:240],
            "rascunho_resposta": str(res.get("rascunho_resposta") or "").strip(),
            "novo_contato_email": novo_em,
            "novo_contato_nome": str(res.get("novo_contato_nome") or "").strip()[:100],
        }
    except Exception:
        emails_achados = re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", texto)
        return {
            "classificacao": "Outros",
            "justificativa": "Classificação automática indisponível; revisão manual recomendada.",
            "rascunho_resposta": "",
            "novo_contato_email": limpar_email(emails_achados[0]) if emails_achados else "",
            "novo_contato_nome": "",
        }


# =============================================================================
# 7. SELETOR "PME OURO" E ORQUESTRADOR RÁPIDO DE LOTE
# =============================================================================

def selecionar_empresas_pme_ouro(
    db,
    limite=15,
    apenas_corporativo=True,
    municipio="",
    termo_atividade="",
    apenas_me_epp=False,
):
    clausulas = [
        "e.descartada_pre_filtro = 0",
        "TRIM(COALESCE(e.enriquecido_em, '')) != ''",
        "UPPER(COALESCE(e.situacao_cadastral, '')) LIKE '%ATIVA%'",
        "TRIM(COALESCE(e.checado_licitacao_em, '')) != ''",
        "COALESCE(e.atuacao_licitacao_sinalizada, 0) = 0",
        "COALESCE(e.opt_out_email, 0) = 0",
        "COALESCE(e.email_invalido, 0) = 0",
        "(TRIM(COALESCE(e.email_complementar, '')) != '' OR TRIM(COALESCE(e.email_receita, '')) != '')",
        "COALESCE(e.temperatura, 'Possível cliente') NOT IN ('Descartado', 'Quente', 'Em contato')",
        "NOT EXISTS (SELECT 1 FROM prospeccao_email_campanha c WHERE c.empresa_id = e.id)",
    ]
    params = []

    if municipio:
        clausulas.append("UPPER(COALESCE(e.municipio, '')) = ?")
        params.append(municipio.strip().upper())

    if termo_atividade:
        like_t = f"%{termo_atividade.strip()}%"
        clausulas.append(
            "(e.atividade_principal LIKE ? OR e.cnaes_secundarios LIKE ? OR e.razao_social LIKE ? OR e.nome_fantasia LIKE ?)"
        )
        params.extend([like_t, like_t, like_t, like_t])

    if apenas_me_epp:
        clausulas.append(
            "(UPPER(COALESCE(e.porte_receita, e.porte_cadastro, '')) IN ('ME', 'EPP', 'MICRO EMPRESA', 'EMPRESA DE PEQUENO PORTE'))"
        )

    buffer_limite = max(limite * 12, 200)
    sql = f"""
        SELECT e.*
        FROM empresas_es_prospeccao e
        WHERE {' AND '.join(clausulas)}
        ORDER BY
            CASE
                WHEN COALESCE(e.capital_social, 0) BETWEEN 50000 AND 1500000 THEN 0
                WHEN COALESCE(e.capital_social, 0) > 0 THEN 1
                ELSE 2
            END ASC,
            CASE
                WHEN UPPER(COALESCE(e.porte_receita, e.porte_cadastro, '')) IN ('EPP', 'ME') THEN 0
                ELSE 1
            END ASC,
            e.id ASC
        LIMIT ?
    """
    params.append(buffer_limite)
    rows = db.execute(sql, params).fetchall()
    freq = carregar_frequencia_emails(db)

    corporativas = []
    genericas = []
    contabilidades_ids = []

    for r in rows:
        emp = dict(r)
        em_raw = emp.get("email_complementar") or emp.get("email_receita") or ""
        cls = classificar_email_empresa(em_raw, freq_emails=freq, socios_qsa=emp.get("socios_qsa") or "")
        emp["_email_class"] = cls

        if cls["tipo"] == "contabilidade":
            contabilidades_ids.append(emp["id"])
            continue
        if cls["tipo"] == "corporativo":
            corporativas.append(emp)
        elif cls["tipo"] == "generico" and not apenas_corporativo:
            genericas.append(emp)

        if len(corporativas) >= limite and apenas_corporativo:
            break
        if (len(corporativas) + len(genericas)) >= limite * 2:
            break

    if contabilidades_ids:
        db.executemany(
            "UPDATE empresas_es_prospeccao SET tipo_email = 'contabilidade' WHERE id = ?",
            [(eid,) for eid in contabilidades_ids],
        )
        db.commit()

    genericas.sort(key=lambda x: (0 if x["_email_class"].get("bate_socio") else 1))
    selecionadas = (corporativas + genericas)[:limite]
    return selecionadas, len(contabilidades_ids)


def processar_lote_triagem(
    db,
    root_path=None,
    limite=10,
    apenas_corporativo=True,
    municipio="",
    termo_atividade="",
    apenas_me_epp=False,
    nome_remetente="Palmeira Licita",
):
    """
    Triagem rápida (modo direto sem IA, com variação de 5 ângulos):
    1. Seleciona PMEs Ouro (barrando contabilidades)
    2. Valida DNS/MX do domínio
    3. Gera cadência de 3 toques consultivos com ângulo distinto por empresa
    4. Grava em prospeccao_email_campanha como aguardando_aprovacao
    """
    selecionadas, qtd_contab_barradas = selecionar_empresas_pme_ouro(
        db=db,
        limite=limite,
        apenas_corporativo=apenas_corporativo,
        municipio=municipio,
        termo_atividade=termo_atividade,
        apenas_me_epp=apenas_me_epp,
    )

    stats = {
        "avaliadas": len(selecionadas),
        "contabilidades_barradas": qtd_contab_barradas,
        "mx_invalidos": 0,
        "rascunhos_criados": 0,
        "com_dados_pncp": 0,
        "detalhes": [],
    }

    dados_pncp_vazio = consultar_dados_reais_pncp_es([])

    for idx_lote, emp in enumerate(selecionadas):
        cls = emp["_email_class"]
        email_destino = cls["email"]
        tipo_email = cls["tipo"]
        dominio = cls["dominio"]

        # 1. Validação MX
        mx_ok, mx_detalhe = validar_dominio_mx(dominio)
        if not mx_ok:
            stats["mx_invalidos"] += 1
            db.execute(
                """
                UPDATE empresas_es_prospeccao
                SET email_invalido = 1,
                    tipo_email = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (tipo_email, emp["id"]),
            )
            db.commit()
            stats["detalhes"].append(
                f"{emp.get('razao_social')}: descartado MX ({dominio} — {mx_detalhe})"
            )
            continue

        # 2. Geração instantânea da cadência consultiva (sem IA) com ângulo distinto
        nome_socio = extrair_primeiro_nome_socio(emp.get("socios_qsa"))
        cadencia = gerar_cadencia_emails(
            empresa_dict=emp,
            nome_socio=nome_socio,
            nome_remetente=nome_remetente,
            indice_lote=idx_lote,
            usar_ia=False,
        )

        # 3. Grava metadados e cria rascunho na fila de aprovação
        db.execute(
            """
            UPDATE empresas_es_prospeccao
            SET tipo_email = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (tipo_email, emp["id"]),
        )

        db.execute(
            """
            INSERT OR IGNORE INTO prospeccao_email_campanha (
                empresa_id, cnpj, email_destino, tipo_email, nome_socio,
                site_url, site_resumo, segmento_real, confianca_segmento,
                dados_pncp_json, status, toque_atual,
                assunto_t1, corpo_t1, corpo_t2, corpo_t3
            )
            VALUES (?, ?, ?, ?, ?, '', '', 'Abordagem consultiva', 'Alta', ?, 'aguardando_aprovacao', 0, ?, ?, ?, ?)
            """,
            (
                emp["id"],
                emp["cnpj"],
                email_destino,
                tipo_email,
                nome_socio,
                json.dumps(dados_pncp_vazio, ensure_ascii=False),
                cadencia["assunto_t1"],
                cadencia["corpo_t1"],
                cadencia["corpo_t2"],
                cadencia["corpo_t3"],
            ),
        )
        db.commit()
        stats["rascunhos_criados"] += 1
        stats["detalhes"].append(
            f"{emp.get('nome_fantasia') or emp.get('razao_social')} -> {email_destino} [Ângulo {(idx_lote % len(ANGULOS_AIDA)) + 1}]"
        )

    return stats