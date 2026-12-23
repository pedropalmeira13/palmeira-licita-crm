import json
import re
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

import requests
from requests.adapters import HTTPAdapter

from servico_pncp import HEADERS_PNCP, buscar_licitacoes_pncp
from servicos.motor_buscas import (
    REGIOES_UFS,
    _avaliar_prazo_e_urgencia,
    _edital_cancelado_ou_invalido,
    _extrair_sequencial_e_url_pncp,
    _termo_bate_no_texto,
    avaliar_indicio_me_epp,
    dividir_termos,
    normalizar_texto,
    obter_segmentos_cliente,
)
from servicos.notificacoes import (
    enviar_email_notificacao,
    enviar_telegram_notificacao,
)

URL_PNCP_SEARCH = "https://pncp.gov.br/api/search/"
MAX_FRENTES_MONITOR = 16
MAX_WORKERS_MONITOR = 4

_ESTADOS_BR = {
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO",
    "MA", "MT", "MS", "MG", "PA", "PB", "PR", "PE", "PI",
    "RJ", "RN", "RS", "RO", "RR", "SC", "SP", "SE", "TO",
}

_thread_local = threading.local()


def _obter_sessao_http():
    """Retorna uma requests.Session persistente por worker de monitoramento."""
    sess = getattr(_thread_local, "monitor_session", None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        sess.headers.update(HEADERS_PNCP)
        _thread_local.monitor_session = sess
    return sess


def _consultar_pncp_search_monitor(termo, pagina=1, tam_pagina=30,
                                   status="recebendo_proposta", uf=None, timeout=16):
    """Consulta /api/search/ com Session persistente e tratamento seguro de erros."""
    params = {
        "q": (termo or "").strip(),
        "tipos_documento": "edital",
        "pagina": int(pagina or 1),
        "tam_pagina": max(1, min(100, int(tam_pagina or 30))),
    }
    if status:
        params["status"] = status
    if uf and len(str(uf).strip()) == 2:
        params["uf"] = str(uf).strip().upper()

    try:
        sess = _obter_sessao_http()
        resp = sess.get(URL_PNCP_SEARCH, params=params, timeout=timeout)
        if resp.status_code == 200:
            if not resp.text or not resp.text.strip():
                return {"items": [], "total": 0}
            return resp.json()
        if resp.status_code == 204:
            return {"items": [], "total": 0}
        print(f"Monitor PNCP Search HTTP {resp.status_code} (termo='{termo}'): {resp.text[:150]}")
        return None
    except requests.exceptions.Timeout:
        print(f"Timeout Monitor PNCP Search (termo='{termo}') após {timeout}s.")
        return None
    except requests.exceptions.ConnectionError as exc:
        print(f"Falha de conexão Monitor PNCP Search (termo='{termo}'): {exc}")
        return None
    except Exception as exc:
        print(f"Erro inesperado Monitor PNCP Search (termo='{termo}'): {exc}")
        return None


def _obter_config_notificacoes(db):
    """Lê a linha única de configuração de notificações e agendamento."""
    try:
        row = db.execute("SELECT * FROM config_notificacoes WHERE id = 1").fetchone()
        if row:
            return dict(row)
    except Exception:
        pass
    return {
        "id": 1,
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 587,
        "smtp_user": "",
        "smtp_password": "",
        "smtp_use_tls": 1,
        "email_destino_padrao": "",
        "email_ativo": 0,
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "telegram_ativo": 0,
        "intervalo_minutos": 60,
        "agendamento_ativo": 1,
        "ultima_execucao_em": None,
    }


def _ufs_do_cliente(cliente):
    """
    Extrai UFs configuradas no perfil do cliente (raio_prioritario / regioes_interesse).
    Retorna None quando vazio ou quando indicar explicitamente abrangência nacional/Brasil.
    """
    raw = cliente.get("raio_prioritario") or cliente.get("regioes_interesse") or ""
    if not raw:
        return None
    norm = normalizar_texto(raw)
    if any(p in norm for p in ("brasil inteiro", "todo brasil", "nacional", "todos os estados")):
        return None

    ufs = set()
    for reg, conjunto_ufs in REGIOES_UFS.items():
        if normalizar_texto(reg) in norm:
            ufs.update(conjunto_ufs)

    for parte in re.split(r"[,;/|\s]+", str(raw)):
        sigla = parte.strip().upper()
        if len(sigla) == 2 and sigla.isalpha() and sigla in _ESTADOS_BR:
            ufs.add(sigla)

    return ufs if ufs else None


def _municipios_do_cliente(cliente):
    """
    Extrai municípios configurados no cadastro do cliente (caso existam em
    municipios_interesse / municipios_json / municipios).
    Retorna (codigos_ibge_set, pares_mun_uf_set).
    """
    codigos_ibge = set()
    pares_mun_uf = set()

    for chave in ("municipios_interesse", "municipios_json", "municipios"):
        raw = cliente.get(chave)
        if not raw:
            continue
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                raw = []
        if isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                cod = str(item.get("codigo_ibge") or item.get("id") or "").strip()
                nome_mun = normalizar_texto(item.get("nome") or item.get("municipio") or "")
                uf_mun = str(item.get("uf") or item.get("ufSigla") or "").strip().upper()[:2]
                if cod:
                    codigos_ibge.add(cod)
                if nome_mun:
                    pares_mun_uf.add((nome_mun, uf_mun))

    return codigos_ibge, pares_mun_uf


def _normalizar_oportunidade_monitor(raw, origem="search", segmento_nome="", termo_match=""):
    """Normaliza item vindo de /api/search/ ou /v1/contratacoes/proposta para monitoramento."""
    if origem == "consulta":
        orgao = raw.get("orgaoEntidade") or {}
        unidade = raw.get("unidadeOrgao") or {}
        cnpj = orgao.get("cnpj") or ""
        ano = str(raw.get("anoCompra") or "").strip()
        seq = raw.get("sequencialCompra")
        num_compra = str(raw.get("numeroCompra") or seq or "").strip()
        num_controle = str(raw.get("numeroControlePNCP") or "").strip()
        seq_str, url_pncp = _extrair_sequencial_e_url_pncp(
            cnpj, ano, seq, num_compra, num_controle, None
        )
        chave = num_controle or url_pncp or f"{cnpj}-{ano}-{seq_str or num_compra}"
        indicio, motivo = avaliar_indicio_me_epp(raw)
        return {
            "segmento_nome": segmento_nome,
            "termo_match": termo_match,
            "numero_controle_pncp": chave,
            "numero_compra": num_compra,
            "ano_compra": ano,
            "orgao_entidade": orgao.get("razaoSocial") or "Órgão não informado",
            "uf": (unidade.get("ufSigla") or "").upper()[:2],
            "municipio": unidade.get("municipioNome") or "",
            "codigo_ibge": str(unidade.get("codigoIbge") or "").strip(),
            "modalidade": raw.get("modalidadeNome") or "Licitação",
            "objeto": (raw.get("objetoCompra") or "").strip(),
            "valor_estimado": float(raw.get("valorTotalEstimado") or 0.0),
            "data_publicacao": raw.get("dataPublicacaoPncp") or "",
            "data_abertura": raw.get("dataAberturaProposta") or "",
            "data_encerramento": raw.get("dataEncerramentoProposta") or "",
            "url_pncp": url_pncp,
            "indicio_me_epp": 1 if indicio else 0,
            "motivo_me_epp": motivo,
        }

    # Padrão: /api/search/
    cnpj = raw.get("orgao_cnpj") or ""
    ano = str(raw.get("ano") or "").strip()
    num_sol = str(raw.get("numero_solicitacao") or "").strip()
    num_controle = str(raw.get("numero_controle_pncp") or "").strip()
    item_url = raw.get("item_url") or ""
    seq_str, url_pncp = _extrair_sequencial_e_url_pncp(
        cnpj, ano, None, num_sol, num_controle, item_url
    )
    chave = num_controle or url_pncp or f"{cnpj}-{ano}-{seq_str or num_sol}"
    indicio, motivo = avaliar_indicio_me_epp(raw)
    return {
        "segmento_nome": segmento_nome,
        "termo_match": termo_match,
        "numero_controle_pncp": chave,
        "numero_compra": num_sol or seq_str,
        "ano_compra": ano,
        "orgao_entidade": raw.get("orgao_nome") or "Órgão não informado",
        "uf": (raw.get("uf") or "").upper()[:2],
        "municipio": raw.get("municipio_nome") or "",
        "codigo_ibge": str(raw.get("codigo_ibge") or "").strip(),
        "modalidade": raw.get("modalidade_licitacao_nome") or "Edital",
        "objeto": (raw.get("description") or raw.get("title") or "").strip(),
        "valor_estimado": float(raw.get("valor_total_estimado") or raw.get("valor_global") or 0.0),
        "data_publicacao": raw.get("data_publicacao_pncp") or "",
        "data_abertura": raw.get("data_inicio_recebimento_propostas") or "",
        "data_encerramento": raw.get("data_fim_recebimento_propostas") or "",
        "url_pncp": url_pncp,
        "indicio_me_epp": 1 if indicio else 0,
        "motivo_me_epp": motivo,
    }


def _frentes_ativas_cliente(db, cliente):
    """
    Retorna lista de frentes a monitorar para o cliente:
    [{'segmento_nome': ..., 'termo': ..., 'frente': 'Material'|'Serviço'}]
    Respeita segmentos ativos de cliente_segmentos (com fallback para palavras_chave do cliente).
    """
    segmentos = obter_segmentos_cliente(db, cliente["id"], cliente)
    frentes = []
    vistos = set()

    for seg in segmentos:
        if int(seg.get("ativo") or 0) != 1:
            continue
        nome_seg = seg.get("nome") or "Segmento Ativo"
        for mat in seg.get("lista_materiais") or []:
            chave = (normalizar_texto(nome_seg), normalizar_texto(mat), "Material")
            if chave[1] and chave not in vistos:
                vistos.add(chave)
                frentes.append({"segmento_nome": nome_seg, "termo": mat, "frente": "Material"})
        for serv in seg.get("lista_servicos") or []:
            chave = (normalizar_texto(nome_seg), normalizar_texto(serv), "Serviço")
            if chave[1] and chave not in vistos:
                vistos.add(chave)
                frentes.append({"segmento_nome": nome_seg, "termo": serv, "frente": "Serviço"})

    if not frentes:
        for mat in dividir_termos(cliente.get("palavras_chave")):
            chave = ("perfil_geral", normalizar_texto(mat), "Material")
            if chave[1] and chave not in vistos:
                vistos.add(chave)
                frentes.append({"segmento_nome": "Perfil Geral", "termo": mat, "frente": "Material"})
        for serv in dividir_termos(cliente.get("palavras_chave_servicos")):
            chave = ("perfil_geral", normalizar_texto(serv), "Serviço")
            if chave[1] and chave not in vistos:
                vistos.add(chave)
                frentes.append({"segmento_nome": "Perfil Geral", "termo": serv, "frente": "Serviço"})

    return frentes


def _consultar_frente_cliente(frente, ufs_consulta, ufs_permitidas, codigos_ibge_permitidos):
    """Consulta uma frente (termo + segmento) no PNCP para o recorte do cliente."""
    termo = frente["termo"]
    termo_norm = normalizar_texto(termo)
    if not termo_norm:
        return []

    resultados_frente = []
    achou_na_frente = False

    for uf_q in ufs_consulta:
        resp = _consultar_pncp_search_monitor(
            termo=termo,
            pagina=1,
            tam_pagina=30,
            status="recebendo_proposta",
            uf=uf_q,
            timeout=16,
        )
        if resp and isinstance(resp.get("items"), list):
            achou_na_frente = True
            for raw in resp["items"]:
                item = _normalizar_oportunidade_monitor(
                    raw,
                    origem="search",
                    segmento_nome=frente["segmento_nome"],
                    termo_match=termo,
                )
                resultados_frente.append((raw, item, termo_norm))

    if not achou_na_frente:
        agora = datetime.now()
        hoje_str = agora.strftime("%Y%m%d")
        fim_str = (agora + timedelta(days=30)).strftime("%Y%m%d")
        uf_unica = next(iter(ufs_permitidas)) if (ufs_permitidas and len(ufs_permitidas) == 1) else None
        ibge_unico = next(iter(codigos_ibge_permitidos)) if len(codigos_ibge_permitidos) == 1 else None
        dados_api = buscar_licitacoes_pncp(
            data_inicial=hoje_str,
            data_final=fim_str,
            pagina=1,
            tamanho_pagina=50,
            uf=uf_unica,
            codigo_municipio_ibge=ibge_unico,
            timeout=16,
        )
        if dados_api and isinstance(dados_api.get("data"), list):
            for raw in dados_api["data"]:
                item = _normalizar_oportunidade_monitor(
                    raw,
                    origem="consulta",
                    segmento_nome=frente["segmento_nome"],
                    termo_match=termo,
                )
                resultados_frente.append((raw, item, termo_norm))

    return resultados_frente


def varrer_novidades_cliente(db, cliente, config_notificacoes=None, notificar=True):
    """
    Varre o PNCP para os segmentos ativos do cliente respeitando o recorte
    geográfico e a faixa de valor cadastrados, registra apenas novidades inéditas
    em monitoramento_alertas (sem duplicar e sem importar automaticamente para contratos)
    e dispara notificações gratuitas (E-mail SMTP + Telegram) quando houver novidades.
    """
    cli = dict(cliente)
    cliente_id = cli["id"]
    nome_cliente = cli.get("nome") or "Cliente"

    frentes = _frentes_ativas_cliente(db, cli)
    if not frentes:
        return {
            "cliente_id": cliente_id,
            "cliente_nome": nome_cliente,
            "novos_alertas": [],
            "total_novos": 0,
            "erros": ["Cliente sem segmentos ativos ou palavras-chave cadastradas."],
            "notificacoes": {"email": None, "telegram": None},
        }

    ufs_permitidas = _ufs_do_cliente(cli)
    codigos_ibge_permitidos, pares_mun_uf_permitidos = _municipios_do_cliente(cli)
    raio_inviavel = {
        u.strip().upper()
        for u in str(cli.get("raio_inviavel") or "").split(",")
        if len(u.strip()) == 2
    }
    valor_min = float(cli.get("valor_minimo") or 0.0)
    valor_max = float(cli.get("valor_maximo") or 0.0)

    frentes_consulta = frentes[:MAX_FRENTES_MONITOR]
    ufs_consulta = (
        sorted(ufs_permitidas)
        if (ufs_permitidas and len(ufs_permitidas) <= 3)
        else [None]
    )

    candidatos_brutos = []
    workers = min(MAX_WORKERS_MONITOR, max(1, len(frentes_consulta)))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futuros = [
            executor.submit(
                _consultar_frente_cliente,
                frente,
                ufs_consulta,
                ufs_permitidas,
                codigos_ibge_permitidos,
            )
            for frente in frentes_consulta
        ]
        for fut in as_completed(futuros):
            try:
                candidatos_brutos.extend(fut.result() or [])
            except Exception as exc:
                print(f"Erro ao processar frente de monitoramento ({nome_cliente}): {exc}")

    candidatos = []
    chaves_lote = set()
    agora = datetime.now()

    for raw, item, termo_norm in candidatos_brutos:
        chave = item["numero_controle_pncp"]
        if chave in chaves_lote:
            continue

        if _edital_cancelado_ou_invalido(raw):
            continue

        esta_vencido, dias_restantes, urgencia = _avaliar_prazo_e_urgencia(
            item.get("data_encerramento"), agora=agora
        )
        if esta_vencido:
            continue

        uf_item = (item.get("uf") or "").upper()
        if uf_item and uf_item in raio_inviavel:
            continue
        if ufs_permitidas is not None and uf_item not in ufs_permitidas:
            continue

        if codigos_ibge_permitidos or pares_mun_uf_permitidos:
            ibge_item = str(item.get("codigo_ibge") or "").strip()
            mun_item = normalizar_texto(item.get("municipio") or "")
            bate_ibge = bool(ibge_item and ibge_item in codigos_ibge_permitidos)
            bate_mun = bool(
                mun_item
                and (
                    (mun_item, uf_item) in pares_mun_uf_permitidos
                    or (mun_item, "") in pares_mun_uf_permitidos
                )
            )
            if not (bate_ibge or bate_mun):
                continue

        val_est = float(item.get("valor_estimado") or 0.0)
        if valor_min > 0 and val_est > 0 and val_est < valor_min:
            continue
        if valor_max > 0 and val_est > valor_max:
            continue

        texto_norm = normalizar_texto(item.get("objeto") or "")
        if not _termo_bate_no_texto(termo_norm, texto_norm, string_exata=False):
            continue

        item["dias_restantes"] = dias_restantes
        item["urgencia"] = urgencia
        chaves_lote.add(chave)
        candidatos.append(item)

    # Prioriza editais com prazo de encerramento mais próximo e maior valor estimado
    candidatos.sort(
        key=lambda x: (
            999999 if x.get("dias_restantes") is None else int(x.get("dias_restantes")),
            -float(x.get("valor_estimado") or 0.0),
        )
    )

    novos_alertas = []
    for item in candidatos:
        cur = db.execute(
            """
            INSERT OR IGNORE INTO monitoramento_alertas (
                cliente_id, segmento_nome, termo_match, numero_controle_pncp,
                numero_compra, ano_compra, orgao_entidade, uf, municipio,
                modalidade, objeto, valor_estimado, data_publicacao,
                data_abertura, data_encerramento, url_pncp, indicio_me_epp,
                motivo_me_epp, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'nao_lida')
            """,
            (
                cliente_id,
                item["segmento_nome"],
                item["termo_match"],
                item["numero_controle_pncp"],
                item["numero_compra"],
                item["ano_compra"],
                item["orgao_entidade"],
                item["uf"],
                item["municipio"],
                item["modalidade"],
                item["objeto"],
                item["valor_estimado"],
                item["data_publicacao"],
                item["data_abertura"],
                item["data_encerramento"],
                item["url_pncp"],
                item["indicio_me_epp"],
                item["motivo_me_epp"],
            ),
        )
        if cur.rowcount and cur.rowcount > 0:
            alerta_salvo = dict(item)
            alerta_salvo["id"] = cur.lastrowid
            alerta_salvo["status"] = "nao_lida"
            novos_alertas.append(alerta_salvo)

    agora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        "UPDATE clientes SET ultimo_monitoramento_em = ? WHERE id = ?",
        (agora_str, cliente_id),
    )

    erros = []
    res_email = None
    res_telegram = None

    if notificar and novos_alertas:
        cfg = config_notificacoes or _obter_config_notificacoes(db)
        if cfg.get("email_ativo"):
            res_email = enviar_email_notificacao(cfg, cli, novos_alertas)
            if res_email.get("ok"):
                ids = [a["id"] for a in novos_alertas if a.get("id")]
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    db.execute(
                        f"UPDATE monitoramento_alertas SET notificado_email = 1 WHERE id IN ({placeholders})",
                        ids,
                    )
            elif res_email.get("erro"):
                erros.append(f"E-mail ({nome_cliente}): {res_email['erro']}")

        if cfg.get("telegram_ativo"):
            res_telegram = enviar_telegram_notificacao(cfg, cli, novos_alertas)
            if res_telegram.get("ok"):
                ids = [a["id"] for a in novos_alertas if a.get("id")]
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    db.execute(
                        f"UPDATE monitoramento_alertas SET notificado_telegram = 1 WHERE id IN ({placeholders})",
                        ids,
                    )
            elif res_telegram.get("erro"):
                erros.append(f"Telegram ({nome_cliente}): {res_telegram['erro']}")

    db.commit()

    return {
        "cliente_id": cliente_id,
        "cliente_nome": nome_cliente,
        "novos_alertas": novos_alertas,
        "total_novos": len(novos_alertas),
        "erros": erros,
        "notificacoes": {"email": res_email, "telegram": res_telegram},
    }


def executar_varredura_geral(db, cliente_id=None, notificar=True):
    """
    Executa a varredura de novidades para um cliente específico ou para todos
    os clientes com monitoramento_ativo == 1.
    """
    cfg = _obter_config_notificacoes(db)

    if cliente_id:
        rows = db.execute("SELECT * FROM clientes WHERE id = ?", (int(cliente_id),)).fetchall()
    else:
        rows = db.execute(
            "SELECT * FROM clientes WHERE COALESCE(monitoramento_ativo, 1) = 1 ORDER BY nome ASC"
        ).fetchall()

    clientes = [dict(r) for r in rows]
    detalhes = []
    total_novos = 0
    todos_erros = []

    for cli in clientes:
        res = varrer_novidades_cliente(db, cli, config_notificacoes=cfg, notificar=notificar)
        detalhes.append(res)
        total_novos += res.get("total_novos") or 0
        todos_erros.extend(res.get("erros") or [])

    agora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        db.execute(
            "UPDATE config_notificacoes SET ultima_execucao_em = ? WHERE id = 1",
            (agora_str,),
        )
        db.commit()
    except Exception:
        pass

    return {
        "clientes_varridos": len(clientes),
        "total_novos": total_novos,
        "detalhes": detalhes,
        "erros": todos_erros,
        "executado_em": agora_str,
    }