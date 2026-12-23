import csv
import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
from collections import Counter
from datetime import datetime, timedelta
from urllib.parse import quote_plus

import requests
from flask import current_app

from servico_pncp import HEADERS_PNCP, consultar_cnpj
from servicos.notificacoes import (
    enviar_email_notificacao,
    enviar_telegram_notificacao,
)

URL_CKAN_ES = "https://dados.es.gov.br/api/action/datastore_search"
RESOURCE_ID_ES = "f3f7fed7-9d67-4616-962e-d3084146eab9"
URL_PNCP_SEARCH = "https://pncp.gov.br/api/search/"

_BASE_PROJETO_ES = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PNCP_LOCAL_DB_PADRAO = os.path.join(_BASE_PROJETO_ES, "instance", "base_mercado_pncp.db")

TEMPERATURAS_VALIDAS = [
    "Possível cliente",
    "Quente",
    "Frio",
    "Em contato",
    "Descartado",
]

TERMOS_RISCO_PRE_FILTRO = (
    "FALIDA",
    "FALENCIA",
    "RECUPERACAO JUDICIAL",
    "LIQUIDACAO",
    "BAIXADA",
    "EXTINTA",
    "INAPTA",
    "SUSPENSA",
)

SEGMENTOS_ES_PALAVRAS = {
    "01. EPI e Segurança do Trabalho": (
        "ROUPAS E ACESSORIOS PARA USO PROFISSIONAL E DE SEGURANCA DO TRABALHO",
        "EQUIPAMENTOS E ACESSORIOS PARA SEGURANCA PESSOAL E PROFISSIONAL",
    ),
    "02. Ferragens, Ferramentas e Solda": (
        "COMERCIO ATACADISTA DE FERRAGENS E FERRAMENTAS",
        "COMERCIO VAREJISTA DE FERRAGENS E FERRAMENTAS",
        "FABRICACAO DE FERRAMENTAS",
    ),
    "03. Material Elétrico e Iluminação (Fornecimento)": (
        "COMERCIO ATACADISTA DE MATERIAL ELETRICO",
        "COMERCIO VAREJISTA DE MATERIAL ELETRICO",
        "COMERCIO ATACADISTA DE EQUIPAMENTOS ELETRICOS",
        "FABRICACAO DE MATERIAL ELETRICO",
        "FABRICACAO DE LUMINARIAS E OUTROS EQUIPAMENTOS DE ILUMINACAO",
        "APARELHOS E EQUIPAMENTOS PARA DISTRIBUICAO E CONTROLE DE ENERGIA ELETRICA",
    ),
    "04. Instalações e Manutenção Elétrica (Serviço)": (
        "INSTALACAO E MANUTENCAO ELETRICA",
        "MANUTENCAO E REPARACAO DE GERADORES, TRANSFORMADORES E MOTORES ELETRICOS",
    ),
    "05. Material Hidráulico, Tubos e Conexões": (
        "COMERCIO VAREJISTA DE MATERIAIS HIDRAULICOS",
        "FABRICACAO DE TUBOS E ACESSORIOS DE MATERIAL PLASTICO",
        "FABRICACAO DE TUBOS DE ACO",
        "COMERCIO ATACADISTA DE BOMBAS E COMPRESSORES",
        "INSTALACOES HIDRAULICAS, SANITARIAS E DE GAS",
    ),
    "06. Óleos, Lubrificantes e Combustíveis": (
        "COMERCIO ATACADISTA DE LUBRIFICANTES",
        "COMERCIO VAREJISTA DE LUBRIFICANTES",
        "FABRICACAO DE OLEOS LUBRIFICANTES",
    ),
    "07. Climatização e Refrigeração": (
        "SISTEMAS CENTRAIS DE AR CONDICIONADO",
        "MAQUINAS E APARELHOS DE REFRIGERACAO E VENTILACAO",
    ),
    "08. Materiais de Construção e Tintas (Fornecimento)": (
        "COMERCIO ATACADISTA DE MATERIAIS DE CONSTRUCAO",
        "COMERCIO VAREJISTA DE MATERIAIS DE CONSTRUCAO",
        "COMERCIO ATACADISTA DE TINTAS, VERNIZES E SIMILARES",
        "COMERCIO VAREJISTA DE TINTAS E MATERIAIS PARA PINTURA",
        "COMERCIO ATACADISTA DE CIMENTO",
        "COMERCIO ATACADISTA DE PRODUTOS SIDERURGICOS",
    ),
    "09. Engenharia, Obras e Reformas (Serviço)": (
        "CONSTRUCAO DE EDIFICIOS",
        "SERVICOS DE ENGENHARIA",
        "OBRAS DE URBANIZACAO",
        "CONSTRUCAO DE RODOVIAS E FERROVIAS",
        "PAVIMENTACAO",
        "SERVICOS DE PINTURA DE EDIFICIOS",
    ),
    "10. Limpeza, Higiene e Descartáveis (Fornecimento)": (
        "PRODUTOS DE HIGIENE, LIMPEZA E CONSERVACAO DOMICILIAR",
        "SANEANTES DOMISSANITARIOS",
        "FABRICACAO DE PRODUTOS DE LIMPEZA E POLIMENTO",
        "COMERCIO ATACADISTA DE EMBALAGENS",
    ),
    "11. Hospitalar, Odontológico e Laboratorial": (
        "USO MEDICO, CIRURGICO, HOSPITALAR E DE LABORATORIOS",
        "COMERCIO ATACADISTA DE PRODUTOS ODONTOLOGICOS",
        "USO ODONTO-MEDICO-HOSPITALAR",
        "COMERCIO VAREJISTA DE ARTIGOS MEDICOS E ORTOPEDICOS",
        "COMERCIO ATACADISTA DE MEDICAMENTOS E DROGAS DE USO HUMANO",
    ),
    "12. TI, Informática e Segurança Eletrônica": (
        "COMERCIO ATACADISTA DE EQUIPAMENTOS DE INFORMATICA",
        "COMERCIO VAREJISTA ESPECIALIZADO DE EQUIPAMENTOS E SUPRIMENTOS DE INFORMATICA",
        "COMPONENTES ELETRONICOS E EQUIPAMENTOS DE TELEFONIA",
        "MONITORAMENTO DE SISTEMAS DE SEGURANCA ELETRONICO",
        "SUPORTE TECNICO, MANUTENCAO E OUTROS SERVICOS EM TECNOLOGIA DA INFORMACAO",
    ),
    "13. Papelaria, Gráfica e Escritório": (
        "COMERCIO ATACADISTA DE ARTIGOS DE ESCRITORIO E DE PAPELARIA",
        "COMERCIO VAREJISTA DE ARTIGOS DE PAPELARIA",
        "IMPRESSAO DE MATERIAL PARA USO PUBLICITARIO",
        "IMPRESSAO DE MATERIAL PARA OUTROS USOS",
        "IMPRESSAO DE MATERIAL DE SEGURANCA",
        "ALUGUEL DE MAQUINAS E EQUIPAMENTOS PARA ESCRITORIO",
    ),
    "14. Mobiliário Corporativo e Escolar": (
        "COMERCIO ATACADISTA DE MOVEIS E ARTIGOS DE COLCHOARIA",
        "FABRICACAO DE MOVEIS COM PREDOMINANCIA DE METAL",
        "FABRICACAO DE MOVEIS COM PREDOMINANCIA DE MADEIRA",
    ),
    "15. Uniformes e Confecção Profissional": (
        "CONFECCAO DE ROUPAS PROFISSIONAIS",
        "FACCAO DE ROUPAS PROFISSIONAIS",
    ),
    "16. Automotivo: Peças, Pneus e Manutenção de Frota": (
        "PECAS E ACESSORIOS NOVOS PARA VEICULOS AUTOMOTORES",
        "PNEUMATICOS E CAMARAS-DE-AR",
        "REFORMA DE PNEUMATICOS USADOS",
        "MANUTENCAO E REPARACAO MECANICA DE VEICULOS AUTOMOTORES",
    ),
    "17. Alimentos Atacado e Merenda": (
        "COMERCIO ATACADISTA DE PRODUTOS ALIMENTICIOS EM GERAL",
        "MERCADORIAS EM GERAL, COM PREDOMINANCIA DE PRODUTOS ALIMENTICIOS",
        "COMERCIO ATACADISTA DE CEREAIS E LEGUMINOSAS",
        "COMERCIO ATACADISTA DE CARNES BOVINAS",
        "COMERCIO ATACADISTA DE LEITE E LATICINIOS",
        "FORNECIMENTO DE ALIMENTOS PREPARADOS PREPONDERANTEMENTE PARA EMPRESAS",
    ),
    "18. Terceirização: Limpeza Predial, Vigilância e Locação": (
        "LIMPEZA EM PREDIOS E EM DOMICILIOS",
        "VIGILANCIA E SEGURANCA PRIVADA",
        "LOCACAO DE AUTOMOVEIS SEM CONDUTOR",
        "LOCACAO DE AUTOMOVEIS COM MOTORISTA",
        "ALUGUEL DE MAQUINAS E EQUIPAMENTOS PARA CONSTRUCAO SEM OPERADOR",
    ),
    "19. Sinalização, Comunicação Visual e Estruturas Metálicas": (
        "ILUMINACAO E SINALIZACAO EM VIAS PUBLICAS",
        "PINTURA PARA SINALIZACAO EM PISTAS RODOVIARIAS",
        "FABRICACAO DE LETRAS, LETREIROS E PLACAS",
        "FABRICACAO DE ESTRUTURAS METALICAS",
    ),
}

SEGMENTOS_ES_EXCLUSOES = {
    "01. EPI e Segurança do Trabalho": (
        "PERICIA TECNICA",
    ),
    "05. Material Hidráulico, Tubos e Conexões": (
        "EXCETO TUBOS",
        "AGUARDENTE",
        "AGUA MINERAL",
        "PEIXES",
        "LAVAGEM",
    ),
    "06. Óleos, Lubrificantes e Combustíveis": (
        "LAVAGEM",
    ),
}

# Nichos adiados temporariamente para a 2ª fila do enriquecimento (consultados só após os elegíveis)
TERMOS_SEM_FIT_PADRAO = (
    "SALAO DE BELEZA",
    "CABELEIREIR",
    "MANICURE",
    "PEDICURE",
    "ESTETICA",
    "BARBEARIA",
    "TATUAGEM",
    "PODOLOGIA",
    "LANCHONETE",
    "RESTAURANTE",
    "BARES",
    "CASA DE CHA",
    "SUCOS",
    "PADARIA",
    "PANIFICACAO",
    "PIZZARIA",
    "HAMBURGUERIA",
    "SORVETERIA",
    "DOCERIA",
    "CONFEITARIA",
    "CAFETERIA",
    "CHURRASCARIA",
    "PET SHOP",
    "COMERCIO VAREJISTA DE ARTIGOS DO VESTUARIO",
    "COMERCIO VAREJISTA DE CALCADOS",
    "BIJUTERIA",
    "JOALHERIA",
    "OTICA",
    "ACADEMIA DE GINASTICA",
    "MOTEL",
    "CASA NOTURNA",
    "ORGANIZACOES RELIGIOSAS",
    "LOTERICA",
    "SEGURO",
    "CORRETAGEM DE SEGUROS",
)

REGIOES_ES_MUNICIPIOS = {
    "Grande Vitória": {
        "VITORIA",
        "VILA VELHA",
        "SERRA",
        "CARIACICA",
        "VIANA",
        "FUNDAO",
        "GUARAPARI",
    },
    "Norte": {
        "LINHARES",
        "SAO MATEUS",
        "ARACRUZ",
        "NOVA VENECIA",
        "BARRA DE SAO FRANCISCO",
        "COLATINA",
        "SOORETAMA",
        "JAGUARE",
        "CONCEICAO DA BARRA",
        "PEDRO CANARIO",
        "PINHEIROS",
        "BOA ESPERANCA",
        "ECOPORANGA",
        "MONTANHA",
        "MUCURICI",
        "PONTO BELO",
        "AGUIA BRANCA",
        "ALTO RIO NOVO",
        "BAIXO GUANDU",
        "GOVERNADOR LINDENBERG",
        "MARILANDIA",
        "PANCAS",
        "SAO DOMINGOS DO NORTE",
        "SAO GABRIEL DA PALHA",
        "VILA VALERIO",
    },
    "Sul": {
        "CACHOEIRO DE ITAPEMIRIM",
        "ITAPEMIRIM",
        "MARATAIZES",
        "ICONHA",
        "PIUMA",
        "ALFREDO CHAVES",
        "ANCHIETA",
        "CASTELO",
        "VARGEM ALTA",
        "MIMOSO DO SUL",
        "MUQUI",
        "ATILIO VIVACQUA",
        "PRESIDENTE KENNEDY",
        "RIO NOVO DO SUL",
        "JERONIMO MONTEIRO",
        "ALEGRE",
        "GUACUI",
        "IUNA",
        "MUNIZ FREIRE",
        "DORES DO RIO PRETO",
        "DIVINO DE SAO LOURENCO",
        "IBITIRAMA",
        "IRUPI",
        "APIACA",
        "BOM JESUS DO NORTE",
        "SAO JOSE DO CALCADO",
    },
    "Serrana": {
        "DOMINGOS MARTINS",
        "MARECHAL FLORIANO",
        "SANTA MARIA DE JETIBA",
        "SANTA TERESA",
        "AFONSO CLAUDIO",
        "BREJETUBA",
        "CONCEICAO DO CASTELO",
        "ITAGUACU",
        "ITARANA",
        "LARANJA DA TERRA",
        "VENDA NOVA DO IMIGRANTE",
    },
}

# Estado global thread-safe do enriquecimento automático cadastral (BrasilAPI)
_BG_LOCK = threading.Lock()
_BG_STATE = {
    "thread_iniciada": False,
    "ativo": True,
    "db_path": "",
    "fila_prioritaria": [],
    "processadas_sessao": 0,
    "descartadas_sessao": 0,
    "falhas_consecutivas": 0,
    "ultima_empresa": "",
    "ultimo_status": "Aguardando início da rotina em segundo plano.",
    "atualizado_em": "",
    "etapa_fila": "1ª Fila (Elegíveis p/ Licitações)",
}

# Estado global thread-safe da varredura automática de licitações no banco local PNCP
_PNCP_BG_LOCK = threading.Lock()
_PNCP_BG_STATE = {
    "thread_iniciada": False,
    "ativo": True,
    "db_path": "",
    "pncp_db_path": PNCP_LOCAL_DB_PADRAO,
    "fila_prioritaria": [],
    "processadas_sessao": 0,
    "com_licitacao_sessao": 0,
    "ultima_empresa": "",
    "ultimo_status": "Aguardando início da varredura local de licitações.",
    "atualizado_em": "",
    "usando_base_local": True,
}


def limpar_cnpj(valor):
    """Mantém apenas os dígitos numéricos do CNPJ."""
    if valor is None:
        return ""
    if isinstance(valor, float) and valor.is_integer():
        valor = str(int(valor))
    s = re.sub(r"\D", "", str(valor))
    if 0 < len(s) < 14:
        s = s.zfill(14)
    return s


def formatar_cnpj(cnpj_limpo):
    """Formata 14 dígitos como 00.000.000/0000-00."""
    c = limpar_cnpj(cnpj_limpo)
    if len(c) != 14:
        return str(cnpj_limpo or "").strip()
    return f"{c[:2]}.{c[2:5]}.{c[5:8]}/{c[8:12]}-{c[12:]}"


def _normalizar_ascii(texto):
    """Remove acentos e normaliza espaços/maiúsculas."""
    if not texto:
        return ""
    s = unicodedata.normalize("NFD", str(texto))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", s).upper().strip()


def montar_expressao_sem_fit_sql():
    """
    Retorna (sql_expr, params) que avalia como verdadeiro quando a empresa
    pertence a um nicho adiado temporariamente (TERMOS_SEM_FIT_PADRAO).
    """
    partes = []
    params = []
    for termo in TERMOS_SEM_FIT_PADRAO:
        partes.append("UPPER(COALESCE(atividade_principal, '')) LIKE ?")
        params.append(f"%{termo}%")
    return "(" + " OR ".join(partes) + ")", params


def identificar_segmento_atividade(atividade_principal, cnaes_secundarios=""):
    """Classifica o segmento comercial considerando CNAE principal e CNAEs secundários com trava de exclusão."""
    txt_principal = _normalizar_ascii(atividade_principal)
    txt_secundario = _normalizar_ascii(cnaes_secundarios)

    if txt_principal:
        for seg_nome, palavras in SEGMENTOS_ES_PALAVRAS.items():
            exclusoes = SEGMENTOS_ES_EXCLUSOES.get(seg_nome, ())
            if any(p in txt_principal for p in palavras) and not any(e in txt_principal for e in exclusoes):
                return seg_nome

    if txt_secundario:
        for seg_nome, palavras in SEGMENTOS_ES_PALAVRAS.items():
            exclusoes = SEGMENTOS_ES_EXCLUSOES.get(seg_nome, ())
            if any(p in txt_secundario for p in palavras) and not any(e in txt_secundario for e in exclusoes):
                return f"{seg_nome} (CNAE Sec.)"

    if not txt_principal and not txt_secundario:
        return "Não informada"
    return "Outros Segmentos"


def empresa_tem_nichos_sem_fit(registro):
    """Identifica nichos tipicamente sem aderência comercial (ex.: lanchonete, salão, barbearia)."""
    txt = _normalizar_ascii(
        " ".join(
            str(registro.get(k) or "")
            for k in ("razao_social", "nome_fantasia", "atividade_principal")
        )
    )
    return any(termo in txt for termo in TERMOS_SEM_FIT_PADRAO)


def classificar_porte_cadastro(razao_social, nome_fantasia, natureza_juridica):
    """
    Classificação inicial a partir da denominação/natureza jurídica cadastral
    antes da consulta oficial da Receita Federal.
    """
    txt = _normalizar_ascii(
        f"{razao_social or ''} {nome_fantasia or ''} {natureza_juridica or ''}"
    )
    if re.search(r"\bEPP\b|EMPRESA DE PEQUENO PORTE", txt):
        return "EPP"
    if re.search(r"\bME\b|MICROEMPRESA", txt):
        return "ME"
    if re.search(r"\bCOOPERATIVA\b|\bCOOP\b", txt):
        return "COOPERATIVA"
    if re.search(r"\bS/?A\b|SOCIEDADE ANONIMA", txt):
        return "S/A"
    if re.search(r"\bLTDA\b|SOCIEDADE LIMITADA", txt):
        return "LTDA"
    if "EMPRESARIO" in txt or "MEI" in txt:
        return "EMPRESÁRIO"
    return "OUTROS"


def avaliar_pre_filtro_risco(registro):
    """
    Verifica indícios de encerramento ou risco antes de gastar consultas externas.
    Retorna (descartar: bool, motivo: str).
    """
    campos_alvo = [
        registro.get("razao_social"),
        registro.get("nome_fantasia"),
        registro.get("complemento"),
        registro.get("natureza_juridica"),
        registro.get("atividade_principal"),
    ]
    texto_unificado = _normalizar_ascii(" | ".join(str(x or "") for x in campos_alvo))
    if not texto_unificado:
        return False, ""

    for termo in TERMOS_RISCO_PRE_FILTRO:
        if termo in texto_unificado:
            return True, f"Indício no cadastro: {termo}"
    return False, ""


def avaliar_descarte_cadastral(situacao, motivo):
    """
    Retorna (deve_descartar: bool, resumo_motivo: str) quando a situação
    cadastral ou o motivo indicar inaptidão, irregularidade, baixa, suspensão
    ou omissão de declarações/impedimento.
    """
    sit_norm = _normalizar_ascii(situacao)
    mot_norm = _normalizar_ascii(motivo)
    combinado = f"{sit_norm} | {mot_norm}".strip(" |")

    if not combinado:
        return False, ""

    termos_motivo_impeditivo = (
        "OMISSAO",
        "OMISSAO DE DECLARACOES",
        "NAO ENTREGA",
        "INAPTA",
        "BAIXADA",
        "SUSPENSA",
        "NULA",
        "IRREGULAR",
        "FALENCIA",
        "LIQUIDACAO",
        "IMPEDIMENTO",
    )
    for termo in termos_motivo_impeditivo:
        if termo in mot_norm:
            return True, f"Motivo cadastral: {str(motivo).strip() or termo}"

    if sit_norm and sit_norm not in ("ATIVA", "ATIVO"):
        for termo in ("INAPT", "BAIXAD", "SUSPENS", "NUL", "IRREGULAR", "FALENC", "LIQUIDAC"):
            if termo in sit_norm:
                return True, f"Situação cadastral: {str(situacao).strip()}"

    return False, ""


def _parse_data_constituicao(valor_data):
    """Extrai datetime de CONSTITUICAO / CONSTITUIÇÃO (ISO, timestamp ou BR)."""
    if not valor_data:
        return None
    s = str(valor_data).strip()
    if not s:
        return None
    formatos = (
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
        "%d/%m/%Y",
        "%d/%m/%Y %H:%M:%S",
    )
    for fmt in formatos:
        try:
            return datetime.strptime(s[:26], fmt)
        except ValueError:
            continue
    if len(s) >= 10:
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d")
        except ValueError:
            pass
    return None


def _eh_empresa_recente(data_constituicao_str, dias_janela=180):
    """Retorna 1 se a data de constituição estiver dentro dos últimos N dias."""
    dt = _parse_data_constituicao(data_constituicao_str)
    if not dt:
        return 0
    limite = datetime.now() - timedelta(days=max(1, int(dias_janela or 180)))
    return 1 if dt >= limite else 0


def obter_regiao_es_municipio(municipio):
    """Retorna a macrorregião do ES para um município ou 'Outros Municípios ES'."""
    mun_norm = _normalizar_ascii(municipio)
    if not mun_norm:
        return "Não informado"
    for regiao, municipios_set in REGIOES_ES_MUNICIPIOS.items():
        if mun_norm in {_normalizar_ascii(m) for m in municipios_set}:
            return regiao
    return "Outros Municípios ES"


def localizar_csv_base_es(root_path=None):
    """Localiza o CSV base na raiz sem alterar ou sobrescrever o original."""
    base_dir = root_path or (current_app.root_path if current_app else os.getcwd())
    candidatos = [
        os.path.join(base_dir, "Relatório Empresas Ativas com cadastro completo.csv"),
        os.path.join(base_dir, "Relatorio Empresas Ativas com cadastro completo.csv"),
        os.path.join(os.getcwd(), "Relatório Empresas Ativas com cadastro completo.csv"),
    ]
    for caminho in candidatos:
        if os.path.isfile(caminho):
            return caminho
    return candidatos[0]


def _extrair_campo(row_dict, *nomes_possiveis):
    """Busca valor por nome exato ou normalizado sem acento/espaço."""
    for nome in nomes_possiveis:
        if nome in row_dict and row_dict[nome] is not None:
            val = str(row_dict[nome]).strip()
            if val and val.lower() not in ("none", "null", "nan"):
                return val
    mapa_norm = {_normalizar_ascii(k): v for k, v in row_dict.items()}
    for nome in nomes_possiveis:
        chave = _normalizar_ascii(nome)
        if chave in mapa_norm and mapa_norm[chave] is not None:
            val = str(mapa_norm[chave]).strip()
            if val and val.lower() not in ("none", "null", "nan"):
                return val
    return ""


def normalizar_registro_es(raw_row, origem="CSV_LOCAL", dias_recente=180):
    """Converte um registro do CSV ou da API CKAN ES para o formato padrão."""
    cnpj = limpar_cnpj(_extrair_campo(raw_row, "CNPJ", "cnpj"))
    if len(cnpj) != 14:
        return None

    razao_social = _extrair_campo(
        raw_row, "NOME EMPRESA", "NOME_EMPRESA", "razao_social"
    ) or f"Empresa CNPJ {formatar_cnpj(cnpj)}"
    nome_fantasia = _extrair_campo(
        raw_row, "NOME FANTASIA", "NOME_FANTASIA", "nome_fantasia"
    )
    nire = _extrair_campo(raw_row, "NIRE", "nire")
    constituicao_raw = _extrair_campo(
        raw_row, "CONSTITUICAO", "CONSTITUIÇÃO", "data_constituicao"
    )
    dt_const = _parse_data_constituicao(constituicao_raw)
    data_constituicao = dt_const.strftime("%Y-%m-%d") if dt_const else constituicao_raw

    logradouro = _extrair_campo(raw_row, "LOGRADOURO", "logradouro")
    numero = _extrair_campo(raw_row, "NUMERO", "NÚMERO", "numero")
    complemento = _extrair_campo(raw_row, "COMPLEMENTO", "complemento")
    bairro = _extrair_campo(raw_row, "BAIRRO", "bairro")
    municipio = _normalizar_ascii(
        _extrair_campo(raw_row, "MUNICIPIO", "MUNICÍPIO", "municipio")
    )
    cep = re.sub(r"\D", "", _extrair_campo(raw_row, "CEP", "cep"))
    cod_nat = _extrair_campo(
        raw_row, "COD NATUREZA JURIDICA", "COD_NATUREZA_JURIDICA", "cod_natureza_juridica"
    )
    nat_jur = _extrair_campo(
        raw_row, "NATUREZA JURIDICA", "NATUREZA_JURIDICA", "natureza_juridica"
    )
    atividade = _extrair_campo(
        raw_row, "ATIVIDADE PRINCIPAL", "ATIVIDADE_PRINCIPAL", "atividade_principal"
    )

    porte_cadastro = classificar_porte_cadastro(razao_social, nome_fantasia, nat_jur)
    eh_recente = _eh_empresa_recente(data_constituicao, dias_janela=dias_recente)

    registro = {
        "cnpj": cnpj,
        "cnpj_formatado": formatar_cnpj(cnpj),
        "nire": nire,
        "razao_social": razao_social,
        "nome_fantasia": nome_fantasia,
        "data_constituicao": data_constituicao,
        "eh_recente": eh_recente,
        "logradouro": logradouro,
        "numero": numero,
        "complemento": complemento,
        "bairro": bairro,
        "municipio": municipio,
        "uf": "ES",
        "cep": cep,
        "cod_natureza_juridica": cod_nat,
        "natureza_juridica": nat_jur,
        "porte_cadastro": porte_cadastro,
        "atividade_principal": atividade,
        "origem_dado": origem,
    }
    descartar, motivo = avaliar_pre_filtro_risco(registro)
    registro["descartada_pre_filtro"] = 1 if descartar else 0
    registro["motivo_descarte"] = motivo
    return registro


def _upsert_registro_es(db, reg, dias_ciclo_15d=15, marcar_ciclo_15d=False, commit=False):
    """
    Insere ou atualiza registro na tabela empresas_es_prospeccao preservando
    porte oficial da Receita, temperatura, último contato, licitações e enriquecimento.
    """
    agora_dt = datetime.now()
    agora_str = agora_dt.strftime("%Y-%m-%d %H:%M:%S")
    prox_15d_str = (agora_dt + timedelta(days=int(dias_ciclo_15d or 15))).strftime(
        "%Y-%m-%d %H:%M:%S"
    )

    existente = db.execute(
        "SELECT id, porte_receita, descartada_pre_filtro, motivo_descarte, ultima_consulta_15d, proxima_consulta_15d FROM empresas_es_prospeccao WHERE cnpj = ?",
        (reg["cnpj"],),
    ).fetchone()

    ult_15d = agora_str if marcar_ciclo_15d else (existente["ultima_consulta_15d"] if existente else None)
    prox_15d = prox_15d_str if marcar_ciclo_15d else (existente["proxima_consulta_15d"] if existente else prox_15d_str)

    if existente:
        porte_final = (existente["porte_receita"] or "").strip() or reg["porte_cadastro"]
        descartada_final = 1 if (int(existente["descartada_pre_filtro"] or 0) == 1 or reg["descartada_pre_filtro"] == 1) else 0
        motivo_final = (existente["motivo_descarte"] or "").strip() or reg["motivo_descarte"]
        db.execute(
            """
            UPDATE empresas_es_prospeccao
            SET cnpj_formatado = ?,
                nire = COALESCE(NULLIF(?, ''), nire),
                razao_social = ?,
                nome_fantasia = COALESCE(NULLIF(?, ''), nome_fantasia),
                data_constituicao = COALESCE(NULLIF(?, ''), data_constituicao),
                eh_recente = ?,
                logradouro = COALESCE(NULLIF(?, ''), logradouro),
                numero = COALESCE(NULLIF(?, ''), numero),
                complemento = COALESCE(NULLIF(?, ''), complemento),
                bairro = COALESCE(NULLIF(?, ''), bairro),
                municipio = COALESCE(NULLIF(?, ''), municipio),
                uf = 'ES',
                cep = COALESCE(NULLIF(?, ''), cep),
                cod_natureza_juridica = COALESCE(NULLIF(?, ''), cod_natureza_juridica),
                natureza_juridica = COALESCE(NULLIF(?, ''), natureza_juridica),
                porte_cadastro = ?,
                atividade_principal = COALESCE(NULLIF(?, ''), atividade_principal),
                origem_dado = ?,
                descartada_pre_filtro = ?,
                motivo_descarte = ?,
                ultima_consulta_15d = COALESCE(?, ultima_consulta_15d),
                proxima_consulta_15d = COALESCE(?, proxima_consulta_15d),
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                reg["cnpj_formatado"],
                reg["nire"],
                reg["razao_social"],
                reg["nome_fantasia"],
                reg["data_constituicao"],
                reg["eh_recente"],
                reg["logradouro"],
                reg["numero"],
                reg["complemento"],
                reg["bairro"],
                reg["municipio"],
                reg["cep"],
                reg["cod_natureza_juridica"],
                reg["natureza_juridica"],
                porte_final,
                reg["atividade_principal"],
                reg["origem_dado"],
                descartada_final,
                motivo_final,
                ult_15d,
                prox_15d,
                existente["id"],
            ),
        )
        if commit:
            db.commit()
        return False
    else:
        db.execute(
            """
            INSERT INTO empresas_es_prospeccao (
                cnpj, cnpj_formatado, nire, razao_social, nome_fantasia,
                data_constituicao, eh_recente, logradouro, numero, complemento,
                bairro, municipio, uf, cep, cod_natureza_juridica, natureza_juridica,
                porte_cadastro, atividade_principal, origem_dado,
                descartada_pre_filtro, motivo_descarte,
                ultima_consulta_15d, proxima_consulta_15d
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ES', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                reg["cnpj"],
                reg["cnpj_formatado"],
                reg["nire"],
                reg["razao_social"],
                reg["nome_fantasia"],
                reg["data_constituicao"],
                reg["eh_recente"],
                reg["logradouro"],
                reg["numero"],
                reg["complemento"],
                reg["bairro"],
                reg["municipio"],
                reg["cep"],
                reg["cod_natureza_juridica"],
                reg["natureza_juridica"],
                reg["porte_cadastro"],
                reg["atividade_principal"],
                reg["origem_dado"],
                reg["descartada_pre_filtro"],
                reg["motivo_descarte"],
                ult_15d,
                prox_15d,
            ),
        )
        if commit:
            db.commit()
        return True


def importar_csv_local_es(db, root_path=None, limite_registros=None, dias_recente=180):
    """
    Lê a planilha local em modo somente-leitura (sem alterar ou sobrescrever o arquivo)
    e carrega/deduplica no SQLite do CRM em lotes de transação para maior velocidade.
    """
    caminho_csv = localizar_csv_base_es(root_path=root_path)
    if not os.path.isfile(caminho_csv):
        return {
            "ok": False,
            "erro": f"Arquivo base não encontrado em: {caminho_csv}",
            "lidas": 0,
            "novas": 0,
            "atualizadas": 0,
            "descartadas_pre_filtro": 0,
            "duplicadas_csv": 0,
        }

    conteudo_linhas = None
    for enc in ("utf-8-sig", "latin-1", "cp1252"):
        try:
            with open(caminho_csv, "r", encoding=enc, newline="") as f:
                amostra = f.read(4096)
                f.seek(0)
                dialeto = csv.Sniffer().sniff(amostra, delimiters=",;\t|")
                reader = csv.DictReader(f, delimiter=dialeto.delimiter)
                conteudo_linhas = list(reader)
                break
        except Exception:
            continue

    if conteudo_linhas is None:
        with open(caminho_csv, "r", encoding="latin-1", newline="") as f:
            conteudo_linhas = list(csv.DictReader(f, delimiter=","))

    lidas = 0
    novas = 0
    atualizadas = 0
    descartadas = 0
    duplicadas_csv = 0
    cnpjs_vistos_lote = set()

    for row in conteudo_linhas:
        lidas += 1
        reg = normalizar_registro_es(row, origem="CSV_LOCAL", dias_recente=dias_recente)
        if not reg:
            continue
        if reg["cnpj"] in cnpjs_vistos_lote:
            duplicadas_csv += 1
            continue
        cnpjs_vistos_lote.add(reg["cnpj"])

        if reg["descartada_pre_filtro"]:
            descartadas += 1

        inserida = _upsert_registro_es(db, reg, marcar_ciclo_15d=False, commit=False)
        if inserida:
            novas += 1
        else:
            atualizadas += 1

        if (novas + atualizadas) % 2500 == 0:
            db.commit()

        if limite_registros and (novas + atualizadas) >= int(limite_registros):
            break

    db.commit()
    return {
        "ok": True,
        "arquivo": os.path.basename(caminho_csv),
        "lidas": lidas,
        "novas": novas,
        "atualizadas": atualizadas,
        "descartadas_pre_filtro": descartadas,
        "duplicadas_csv": duplicadas_csv,
    }


def aplicar_pre_filtro_banco(db):
    """Reaplica o pré-filtro de encerramento/risco nos registros do SQLite sem mexer no CSV."""
    linhas = db.execute(
        """
        SELECT id, razao_social, nome_fantasia, complemento,
               natureza_juridica, atividade_principal,
               situacao_cadastral, motivo_situacao_cadastral,
               descartada_pre_filtro
        FROM empresas_es_prospeccao
        """
    ).fetchall()

    alteradas = 0
    descartadas_total = 0
    for r in linhas:
        descartar, motivo = avaliar_pre_filtro_risco(dict(r))
        if not descartar:
            descartar, motivo = avaliar_descarte_cadastral(
                r["situacao_cadastral"], r["motivo_situacao_cadastral"]
            )
        novo_flag = 1 if descartar else 0
        if novo_flag:
            descartadas_total += 1
        if int(r["descartada_pre_filtro"] or 0) != novo_flag:
            db.execute(
                "UPDATE empresas_es_prospeccao SET descartada_pre_filtro = ?, motivo_descarte = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (novo_flag, motivo, r["id"]),
            )
            alteradas += 1
    db.commit()
    return {"alteradas": alteradas, "descartadas_total": descartadas_total}


def _notificar_novidades_es(db, novas_empresas):
    """Dispara notificações via canais já configurados em config_notificacoes."""
    if not novas_empresas:
        return {"email_enviado": False, "telegram_enviado": False, "detalhes": []}

    detalhes = []
    email_ok = False
    telegram_ok = False

    try:
        cfg_row = db.execute("SELECT * FROM config_notificacoes WHERE id = 1").fetchone()
        cfg = dict(cfg_row) if cfg_row else {}
    except Exception:
        cfg = {}

    itens_alerta = []
    for emp in novas_empresas[:15]:
        itens_alerta.append(
            {
                "segmento_nome": "Empresas ES (Ciclo 15 Dias)",
                "termo_match": emp.get("atividade_principal") or "Nova empresa",
                "orgao_entidade": f"{emp.get('razao_social')} (CNPJ {emp.get('cnpj_formatado')})",
                "uf": "ES",
                "municipio": emp.get("municipio") or "ES",
                "modalidade": emp.get("porte_cadastro") or "Cadastro ES",
                "numero_compra": "",
                "ano_compra": "",
                "valor_estimado": 0.0,
                "objeto": (
                    f"Constituição: {emp.get('data_constituicao') or '—'} | "
                    f"Atividade: {emp.get('atividade_principal') or '—'} | "
                    f"Endereço: {emp.get('logradouro') or ''}, {emp.get('numero') or ''} - {emp.get('bairro') or ''}"
                ),
                "url_pncp": "https://dados.es.gov.br",
                "indicio_me_epp": 1 if emp.get("porte_cadastro") in ("ME", "EPP") else 0,
            }
        )

    cliente_resumo = {
        "nome": "Prospecção Empresas ES",
        "empresa": "Palmeira Licita — Base ES",
        "enviar_copia_email": 0,
    }

    if cfg.get("email_ativo"):
        res_mail = enviar_email_notificacao(
            config=cfg,
            cliente=cliente_resumo,
            alertas=itens_alerta,
            assunto_custom=f"[Palmeira Licita] {len(novas_empresas)} nova(s) empresa(s) detectada(s) no ES (ciclo 15d)",
            titulo_cabecalho="Novas Empresas no ES (Atualização 15 Dias)",
        )
        email_ok = bool(res_mail.get("ok"))
        if res_mail.get("erro"):
            detalhes.append(f"E-mail: {res_mail['erro']}")

    if cfg.get("telegram_ativo"):
        res_tg = enviar_telegram_notificacao(
            config=cfg,
            cliente=cliente_resumo,
            alertas=itens_alerta,
            cabecalho_custom="Novidades Empresas ES (15 Dias)",
        )
        telegram_ok = bool(res_tg.get("ok"))
        if res_tg.get("erro"):
            detalhes.append(f"Telegram: {res_tg['erro']}")

    return {
        "email_enviado": email_ok,
        "telegram_enviado": telegram_ok,
        "detalhes": detalhes,
    }


def sincronizar_ckan_es_15_dias(
    db,
    municipio="",
    termo="",
    limit=200,
    max_paginas=2,
    dias_recente=180,
    notificar=True,
):
    """
    Consulta a API CKAN DataStore do ES para buscar novidades/empresas recentes,
    atualiza o controle de 15 dias no SQLite e dispara notificações se houver novas.
    """
    novas_salvas = []
    atualizadas_salvas = 0
    descartadas_api = 0
    total_api = 0
    erros = []

    mun_filtro = _normalizar_ascii(municipio)
    termo_filtro = (termo or "").strip()

    for pagina in range(max_paginas):
        offset = pagina * int(limit)
        params = {
            "resource_id": RESOURCE_ID_ES,
            "limit": int(limit),
            "offset": offset,
            "sort": "_id desc",
            "include_total": "true",
        }
        if mun_filtro:
            params["filters"] = json.dumps({"MUNICIPIO": mun_filtro}, ensure_ascii=False)
        if termo_filtro:
            params["q"] = termo_filtro

        try:
            resp = requests.get(URL_CKAN_ES, params=params, timeout=20)
            if resp.status_code != 200:
                erros.append(f"API Dados Abertos ES retornou HTTP {resp.status_code}.")
                break
            payload = resp.json() if resp.text else {}
            if not payload.get("success"):
                erros.append("API Dados Abertos ES retornou success=false.")
                break
            result = payload.get("result") or {}
            total_api = int(result.get("total") or total_api)
            records = result.get("records") or []
            if not records:
                break

            for raw in records:
                reg = normalizar_registro_es(
                    raw, origem="CKAN_ES_15D", dias_recente=dias_recente
                )
                if not reg:
                    continue
                if reg["descartada_pre_filtro"]:
                    descartadas_api += 1

                inserida = _upsert_registro_es(
                    db, reg, dias_ciclo_15d=15, marcar_ciclo_15d=True, commit=False
                )
                if inserida:
                    novas_salvas.append(reg)
                else:
                    atualizadas_salvas += 1

            if len(records) < int(limit):
                break
        except requests.exceptions.Timeout:
            erros.append("Timeout ao consultar a API de Dados Abertos do ES.")
            break
        except requests.exceptions.ConnectionError:
            erros.append("Falha de conexão com dados.es.gov.br.")
            break
        except Exception as exc:
            erros.append(f"Erro na sincronização CKAN ES: {exc}")
            break

    agora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    prox_15d_str = (datetime.now() + timedelta(days=15)).strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        """
        UPDATE empresas_es_prospeccao
        SET ultima_consulta_15d = ?,
            proxima_consulta_15d = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE descartada_pre_filtro = 0
          AND (proxima_consulta_15d IS NULL OR proxima_consulta_15d <= ?)
        """,
        (agora_str, prox_15d_str, agora_str),
    )

    if novas_salvas:
        resumo_novos = ", ".join(
            f"{e['razao_social']} ({e['cnpj_formatado']})" for e in novas_salvas[:5]
        )
        db.execute(
            "INSERT INTO historico (cliente_id, tipo, descricao) VALUES (NULL, ?, ?)",
            (
                "Prospecção ES (15d)",
                f"Ciclo de 15 dias detectou {len(novas_salvas)} nova(s) empresa(s) no ES: {resumo_novos}.",
            ),
        )

    db.commit()

    notif = {"email_enviado": False, "telegram_enviado": False, "detalhes": []}
    if notificar and novas_salvas:
        notif = _notificar_novidades_es(db, novas_salvas)

    return {
        "ok": len(erros) == 0 or len(novas_salvas) > 0 or atualizadas_salvas > 0,
        "total_api": total_api,
        "novas": len(novas_salvas),
        "atualizadas": atualizadas_salvas,
        "descartadas_pre_filtro": descartadas_api,
        "novas_empresas": novas_salvas[:20],
        "notificacoes": notif,
        "erros": erros,
    }


def _classificar_fila_pncp(total_contratos, meses_ativos, houve_falha=False):
    """
    Classifica em Topo (P1), Meio (P2) ou Final (P3) da fila:
    - Topo da fila (P1): sem contrato no PNCP (abordagem direta ao decisor).
    - Meio da fila (P2): atuação pontual/esporádica.
    - Final da fila (P3): atuação recorrente no PNCP.
    """
    if total_contratos == 0:
        if houve_falha:
            return {
                "codigo": "VERIFICAR",
                "ordem": 2,
                "rotulo": "Reconsultar (PNCP oscilou)",
            }
        return {
            "codigo": "ALTA",
            "ordem": 1,
            "rotulo": "Topo da Fila (P1 · Sem contrato no PNCP)",
        }
    if total_contratos <= 2 and (meses_ativos or 1) <= 2:
        return {
            "codigo": "MEDIA",
            "ordem": 2,
            "rotulo": "Meio da Fila (P2 · Pontual)",
        }
    return {
        "codigo": "BAIXA",
        "ordem": 3,
        "rotulo": "Fim da Fila (P3 · Recorrente no PNCP)",
    }


def _resolver_pncp_local_db_path(pncp_db_path=None):
    if pncp_db_path and os.path.isfile(pncp_db_path):
        return pncp_db_path
    try:
        if current_app and current_app.root_path:
            cand = os.path.join(current_app.root_path, "instance", "base_mercado_pncp.db")
            if os.path.isfile(cand):
                return cand
    except Exception:
        pass
    if os.path.isfile(PNCP_LOCAL_DB_PADRAO):
        return PNCP_LOCAL_DB_PADRAO
    return None


def _consultar_lote_base_local_pncp(cnpjs_limpos, pncp_db_path=None):
    """
    Consulta em lote os CNPJs na base local `base_mercado_pncp.db` (resultados_14133)
    usando o índice `idx_res_forn`. Retorna dict {cnpj_limpo: dict_resumo} ou None se indisponível.
    """
    caminho = _resolver_pncp_local_db_path(pncp_db_path)
    if not caminho or not cnpjs_limpos:
        return None

    unicos = sorted({limpar_cnpj(c) for c in cnpjs_limpos if len(limpar_cnpj(c)) == 14})
    if not unicos:
        return {}

    conn = None
    try:
        conn = sqlite3.connect(caminho, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")

        placeholders = ",".join("?" for _ in unicos)
        rows = conn.execute(
            f"""
            SELECT
                ni_fornecedor,
                COUNT(DISTINCT COALESCE(NULLIF(numero_controle_pncp, ''), id_compra, id_compra_item)) AS total_contratacoes,
                COUNT(*) AS total_itens,
                COUNT(DISTINCT NULLIF(orgao_cnpj, '')) AS total_orgaos,
                COUNT(DISTINCT SUBSTR(COALESCE(data_resultado, ''), 1, 7)) AS meses_ativos,
                COALESCE(SUM(COALESCE(valor_total_homologado, 0.0)), 0.0) AS valor_total,
                MAX(data_resultado) AS ultima_data
            FROM resultados_14133
            WHERE ni_fornecedor IN ({placeholders})
            GROUP BY ni_fornecedor
            """,
            unicos,
        ).fetchall()

        achados = {limpar_cnpj(r["ni_fornecedor"]): dict(r) for r in rows}
        saida = {}
        for c in unicos:
            info = achados.get(c)
            if info and int(info.get("total_contratacoes") or 0) > 0:
                total = int(info["total_contratacoes"])
                meses = int(info.get("meses_ativos") or 1)
                orgaos = int(info.get("total_orgaos") or 0)
                valor_total = float(info.get("valor_total") or 0.0)
                itens = int(info.get("total_itens") or 0)
                fila = _classificar_fila_pncp(total, meses, houve_falha=False)
                resumo = (
                    f"{fila['rotulo']} — {total} contratação(ões) / {itens} item(ns) homologado(s) "
                    f"na base local PNCP (2025+) em {orgaos} órgão(s) "
                    f"(soma: R$ {valor_total:,.2f}). Contato e importação liberados."
                )
                saida[c] = {
                    "ok": True,
                    "fonte": "base_local_pncp",
                    "sinalizada": 1,
                    "total_contratos": total,
                    "valor_total": valor_total,
                    "fila_codigo": fila["codigo"],
                    "fila_ordem": fila["ordem"],
                    "fila_rotulo": fila["rotulo"],
                    "resumo": resumo,
                    "avisos": [],
                }
            else:
                fila = _classificar_fila_pncp(0, 0, houve_falha=False)
                saida[c] = {
                    "ok": True,
                    "fonte": "base_local_pncp",
                    "sinalizada": 0,
                    "total_contratos": 0,
                    "valor_total": 0.0,
                    "fila_codigo": fila["codigo"],
                    "fila_ordem": fila["ordem"],
                    "fila_rotulo": fila["rotulo"],
                    "resumo": (
                        f"{fila['rotulo']} — Nenhuma homologação encontrada na base local PNCP (2025+) "
                        f"(não exclui estatais Lei 13.303/2016 ou portais locais)."
                    ),
                    "avisos": [],
                }
        return saida
    except Exception:
        return None
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def checar_atuacao_pncp_empresa(cnpj, anos_retroativos=2, timeout=12, usar_base_local=True, pncp_db_path=None):
    """
    Verifica participação como vencedora/homologada no PNCP.
    Prioriza a base local `instance/base_mercado_pncp.db` (instantânea) e usa a API
    pública do PNCP como fallback caso a base local não esteja disponível.
    """
    cnpj_limpo = limpar_cnpj(cnpj)
    if len(cnpj_limpo) != 14:
        return {
            "ok": False,
            "sinalizada": False,
            "total_contratos": 0,
            "valor_total": 0.0,
            "fila_codigo": "VERIFICAR",
            "fila_ordem": 2,
            "fila_rotulo": "Reconsultar",
            "resumo": "CNPJ inválido para checagem no PNCP.",
            "erro": "CNPJ inválido.",
        }

    if usar_base_local:
        mapa_local = _consultar_lote_base_local_pncp([cnpj_limpo], pncp_db_path=pncp_db_path)
        if mapa_local is not None and cnpj_limpo in mapa_local:
            return mapa_local[cnpj_limpo]

    data_corte = (
        datetime.now().date() - timedelta(days=365 * max(1, int(anos_retroativos or 2)))
    ).isoformat()
    encontrados = []
    avisos = []
    meses_set = set()

    sessao = requests.Session()
    sessao.headers.update(HEADERS_PNCP)
    try:
        for pagina in range(1, 3):
            params = {
                "q": cnpj_limpo,
                "tipos_documento": "contrato",
                "pagina": pagina,
                "tam_pagina": 100,
                "ordenacao": "-data",
            }
            resp = sessao.get(URL_PNCP_SEARCH, params=params, timeout=timeout)
            if resp.status_code == 204:
                break
            if resp.status_code != 200:
                avisos.append(f"PNCP HTTP {resp.status_code}.")
                break
            dados = resp.json() if resp.text and resp.text.strip() else {}
            itens = dados.get("items") or []
            if not itens:
                break

            for raw in itens:
                if raw.get("cancelado") is True:
                    continue
                if limpar_cnpj(raw.get("fornecedor_ni")) != cnpj_limpo:
                    continue
                data_ref = str(
                    raw.get("data_assinatura") or raw.get("data_publicacao_pncp") or ""
                ).strip()[:10]
                if not data_ref or data_ref >= data_corte:
                    encontrados.append(raw)
                    if len(data_ref) >= 7:
                        meses_set.add(data_ref[:7])

            if len(itens) < 100:
                break
    except requests.exceptions.Timeout:
        avisos.append("Timeout ao consultar o PNCP.")
    except requests.exceptions.ConnectionError:
        avisos.append("Falha de conexão com o PNCP.")
    except Exception as exc:
        avisos.append(f"Erro na consulta PNCP: {exc}")
    finally:
        sessao.close()

    total = len(encontrados)
    valor_total = sum(float(item.get("valor_global") or 0.0) for item in encontrados)
    orgaos = {
        str(item.get("orgao_nome") or "").strip()
        for item in encontrados
        if item.get("orgao_nome")
    }
    houve_falha = bool(avisos) and total == 0
    fila = _classificar_fila_pncp(total, len(meses_set), houve_falha=houve_falha)

    if total > 0:
        resumo = (
            f"{fila['rotulo']} — {total} contrato(s) no PNCP em {len(orgaos)} órgão(s) "
            f"(soma informada: R$ {valor_total:,.2f}). Contato e importação liberados."
        )
        sinalizada = 1
    else:
        resumo = (
            f"{fila['rotulo']} — Nenhum contrato no PNCP no recorte "
            f"(não exclui estatais Lei 13.303/2016 ou portais locais)."
        )
        sinalizada = 0

    return {
        "ok": True,
        "fonte": "api_pncp",
        "sinalizada": sinalizada,
        "total_contratos": total,
        "valor_total": valor_total,
        "fila_codigo": fila["codigo"],
        "fila_ordem": fila["ordem"],
        "fila_rotulo": fila["rotulo"],
        "resumo": resumo,
        "avisos": avisos,
    }


def montar_url_busca_google_es(cnpj, razao_social=""):
    """Monta URL manual de pesquisa no Google (abre em nova guia, sem IA)."""
    cnpj_fmt = formatar_cnpj(cnpj)
    if cnpj_fmt:
        q = f'"{cnpj_fmt}" ("pregão" OR "contrato" OR "ata de registro" OR "licitação")'
    else:
        q = f'"{razao_social}" ("pregão" OR "contrato" OR "licitação")'
    return f"https://www.google.com/search?q={quote_plus(q)}"


def consultar_dados_complementares_individual(cnpj):
    """Consulta sob demanda dados cadastrais e contatos oficiais da Receita via BrasilAPI."""
    cnpj_limpo = limpar_cnpj(cnpj)
    if len(cnpj_limpo) != 14:
        return {"ok": False, "mensagem": "CNPJ inválido."}

    dados = consultar_cnpj(cnpj_limpo)
    if not dados or dados.get("_nao_encontrado"):
        return {
            "ok": False,
            "mensagem": "Consulta externa indisponível ou sem retorno para este CNPJ no momento.",
        }

    return {
        "ok": True,
        "razao_social": dados.get("razao_social") or "",
        "nome_fantasia": dados.get("nome_fantasia") or "",
        "uf": dados.get("uf") or "",
        "porte": dados.get("porte") or "",
        "situacao_cadastral": dados.get("situacao_cadastral") or "",
        "motivo_situacao_cadastral": dados.get("motivo_situacao_cadastral") or "",
        "capital_social": dados.get("capital_social"),
        "cnaes": dados.get("cnaes") or [],
        "cnaes_secundarios_texto": dados.get("cnaes_secundarios_texto") or "",
        "socios_texto": dados.get("socios_texto") or "",
        "regime_tributario": dados.get("regime_tributario") or "",
        "telefone": dados.get("telefone") or "",
        "email": dados.get("email") or "",
        "mensagem": (
            "Consulta cadastral concluída. Dados oficiais da Receita (porte, CNAEs secundários, "
            "sócios, regime e contatos públicos) atualizados no card."
        ),
    }


# -------------------------------------------------------------------------
# MOTOR DE ENRIQUECIMENTO AUTOMÁTICO EM SEGUNDO PLANO (BRASILAPI)
# -------------------------------------------------------------------------

def aplicar_dados_cadastrais_empresa(conn, empresa_id, temperatura_atual, motivo_atual, dados, agora_str):
    """
    Grava o retorno da consulta cadastral (incluindo porte oficial) e aplica
    corte automático (descartada_pre_filtro = 1 + Descartado) quando inapta/baixada/suspensa.
    """
    sit = str(dados.get("situacao_cadastral") or "").strip()
    mot = str(dados.get("motivo_situacao_cadastral") or "").strip()
    cap = dados.get("capital_social")
    porte_rec = str(dados.get("porte") or "").strip().upper()
    cnaes_sec = str(dados.get("cnaes_secundarios_texto") or "").strip()
    socios_txt = str(dados.get("socios_texto") or "").strip()
    regime_txt = str(dados.get("regime_tributario") or "").strip()
    tel_rec = str(dados.get("telefone") or "").strip()
    email_rec = str(dados.get("email") or "").strip()

    deve_descartar, motivo_desc = avaliar_descarte_cadastral(sit, mot)
    nova_temp = temperatura_atual or "Possível cliente"
    novo_motivo_desc = motivo_atual or ""
    descartada = False
    flag_descarte_banco = 0

    if deve_descartar and nova_temp not in ("Quente", "Em contato"):
        nova_temp = "Descartado"
        descartada = True
        flag_descarte_banco = 1
        if motivo_desc:
            novo_motivo_desc = motivo_desc

    conn.execute(
        """
        UPDATE empresas_es_prospeccao
        SET situacao_cadastral = ?,
            motivo_situacao_cadastral = ?,
            capital_social = COALESCE(?, capital_social),
            porte_receita = CASE WHEN ? != '' THEN ? ELSE porte_receita END,
            porte_cadastro = CASE WHEN ? != '' THEN ? ELSE porte_cadastro END,
            cnaes_secundarios = CASE WHEN ? != '' THEN ? ELSE cnaes_secundarios END,
            socios_qsa = CASE WHEN ? != '' THEN ? ELSE socios_qsa END,
            regime_tributario = CASE WHEN ? != '' THEN ? ELSE regime_tributario END,
            telefone_receita = CASE WHEN ? != '' THEN ? ELSE telefone_receita END,
            email_receita = CASE WHEN ? != '' THEN ? ELSE email_receita END,
            checado_cadastro_em = ?,
            enriquecido_em = ?,
            prioridade_bg = 0,
            descartada_pre_filtro = CASE WHEN ? = 1 THEN 1 ELSE descartada_pre_filtro END,
            temperatura = ?,
            motivo_descarte = CASE WHEN ? != '' THEN ? ELSE motivo_descarte END,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (
            sit,
            mot,
            cap,
            porte_rec,
            porte_rec,
            porte_rec,
            porte_rec,
            cnaes_sec,
            cnaes_sec,
            socios_txt,
            socios_txt,
            regime_txt,
            regime_txt,
            tel_rec,
            tel_rec,
            email_rec,
            email_rec,
            agora_str,
            agora_str,
            flag_descarte_banco,
            nova_temp,
            novo_motivo_desc,
            novo_motivo_desc,
            empresa_id,
        ),
    )
    return descartada, sit, mot, cap


def _escolher_proximo_alvo_bg(conn):
    """Seleciona a próxima empresa pendente (priorizando filtro selecionado persistente no SQLite)."""
    with _BG_LOCK:
        fila_prio = list(_BG_STATE["fila_prioritaria"])

    while fila_prio:
        cand_id = fila_prio.pop(0)
        with _BG_LOCK:
            if _BG_STATE["fila_prioritaria"] and _BG_STATE["fila_prioritaria"][0] == cand_id:
                _BG_STATE["fila_prioritaria"].pop(0)
        row = conn.execute(
            """
            SELECT id, cnpj, razao_social, temperatura, motivo_descarte
            FROM empresas_es_prospeccao
            WHERE id = ?
              AND descartada_pre_filtro = 0
              AND (enriquecido_em IS NULL OR TRIM(enriquecido_em) = '')
            """,
            (cand_id,),
        ).fetchone()
        if row:
            with _BG_LOCK:
                _BG_STATE["etapa_fila"] = "Fila Prioritária (Filtro Selecionado)"
            return row

    row_prio_db = conn.execute(
        """
        SELECT id, cnpj, razao_social, temperatura, motivo_descarte
        FROM empresas_es_prospeccao
        WHERE descartada_pre_filtro = 0
          AND prioridade_bg = 1
          AND (enriquecido_em IS NULL OR TRIM(enriquecido_em) = '')
        ORDER BY eh_recente DESC, id ASC
        LIMIT 1
        """
    ).fetchone()
    if row_prio_db:
        with _BG_LOCK:
            _BG_STATE["etapa_fila"] = "Fila Prioritária (Filtro Selecionado)"
        return row_prio_db

    row = conn.execute(
        """
        SELECT id, cnpj, razao_social, temperatura, motivo_descarte
        FROM empresas_es_prospeccao
        WHERE descartada_pre_filtro = 0
          AND (enriquecido_em IS NULL OR TRIM(enriquecido_em) = '')
        ORDER BY
            eh_recente DESC,
            CASE WHEN temperatura IN ('Quente', 'Em contato') THEN 0 ELSE 1 END ASC,
            id ASC
        LIMIT 1
        """
    ).fetchone()
    if row:
        with _BG_LOCK:
            _BG_STATE["etapa_fila"] = "Base Geral ES"
        return row


def _loop_enriquecimento_bg():
    """Thread daemon cadenciada (1,8s) para enriquecer CNPJs no SQLite evitando HTTP 429."""
    time.sleep(2)
    while True:
        with _BG_LOCK:
            ativo = _BG_STATE["ativo"]
            db_path = _BG_STATE["db_path"]

        if not ativo or not db_path or not os.path.exists(db_path):
            time.sleep(2)
            continue

        conn = None
        try:
            conn = sqlite3.connect(db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=30000")

            alvo = _escolher_proximo_alvo_bg(conn)
            if not alvo:
                with _BG_LOCK:
                    _BG_STATE["ativo"] = False
                    _BG_STATE["etapa_fila"] = "Concluído"
                    _BG_STATE["ultimo_status"] = "Base 100% enriquecida. Segundo plano concluído."
                    _BG_STATE["atualizado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
                conn.close()
                time.sleep(5)
                continue

            dados = consultar_cnpj(alvo["cnpj"])
            agora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            if dados and dados.get("_nao_encontrado"):
                conn.execute(
                    """
                    UPDATE empresas_es_prospeccao
                    SET enriquecido_em = ?,
                        checado_cadastro_em = ?,
                        prioridade_bg = 0,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (f"SEM_RETORNO:{agora_str}", agora_str, alvo["id"]),
                )
                conn.commit()
                conn.close()
                with _BG_LOCK:
                    _BG_STATE["processadas_sessao"] += 1
                    _BG_STATE["falhas_consecutivas"] = 0
                    _BG_STATE["ultima_empresa"] = f"{alvo['razao_social']} (Sem base Receita)"
                    _BG_STATE["ultimo_status"] = "Enriquecendo cadastro, porte, CNAEs, sócios e contatos..."
                    _BG_STATE["atualizado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
                time.sleep(0.6)
                continue

            if dados:
                descartada, sit, _, _ = aplicar_dados_cadastrais_empresa(
                    conn,
                    alvo["id"],
                    alvo["temperatura"],
                    alvo["motivo_descarte"],
                    dados,
                    agora_str,
                )
                conn.commit()
                with _BG_LOCK:
                    _BG_STATE["processadas_sessao"] += 1
                    if descartada:
                        _BG_STATE["descartadas_sessao"] += 1
                    _BG_STATE["falhas_consecutivas"] = 0
                    _BG_STATE["ultima_empresa"] = f"{alvo['razao_social']} ({sit or 'OK'})"
                    _BG_STATE["ultimo_status"] = "Enriquecendo cadastro, porte, CNAEs, sócios e contatos..."
                    _BG_STATE["atualizado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
                conn.close()
                time.sleep(1.8)
            else:
                with _BG_LOCK:
                    _BG_STATE["falhas_consecutivas"] += 1
                    falhas = _BG_STATE["falhas_consecutivas"]

                if falhas <= 2:
                    espera = (5, 10)[falhas - 1]
                    with _BG_LOCK:
                        _BG_STATE["ultimo_status"] = f"API externa oscilou / limite ({falhas}/2). Aguardando {espera}s para retomar..."
                        _BG_STATE["atualizado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
                    conn.close()
                    time.sleep(espera)
                else:
                    conn.execute(
                        """
                        UPDATE empresas_es_prospeccao
                        SET enriquecido_em = ?,
                            checado_cadastro_em = ?,
                            prioridade_bg = 0,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """,
                        (f"SEM_RETORNO:{agora_str}", agora_str, alvo["id"]),
                    )
                    conn.commit()
                    conn.close()
                    with _BG_LOCK:
                        _BG_STATE["falhas_consecutivas"] = 0
                        _BG_STATE["ultimo_status"] = "Avançando na fila após oscilação externa."
                        _BG_STATE["atualizado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
                    time.sleep(2.0)

        except Exception as exc:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass
            with _BG_LOCK:
                _BG_STATE["ultimo_status"] = f"Pausa breve por contenção: {str(exc)[:90]}"
                _BG_STATE["atualizado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
            time.sleep(2)


def iniciar_worker_enriquecimento_es(app):
    """Inicializa a thread daemon de enriquecimento em segundo plano junto com o Flask."""
    db_path = os.path.join(app.root_path, "instance", "database.db")
    with _BG_LOCK:
        _BG_STATE["db_path"] = db_path
        if _BG_STATE["thread_iniciada"]:
            return
        _BG_STATE["thread_iniciada"] = True

    t = threading.Thread(
        target=_loop_enriquecimento_bg,
        daemon=True,
        name="palmeira-es-enriquecimento-bg",
    )
    t.start()


def iniciar_enriquecimento_es_bg(db_path=None, ids_prioritarios=None):
    """Ativa/retoma o enriquecimento em segundo plano, opcionalmente priorizando uma lista de IDs."""
    with _BG_LOCK:
        if db_path:
            _BG_STATE["db_path"] = db_path
        if ids_prioritarios:
            vistos = set(_BG_STATE["fila_prioritaria"])
            novos = [int(i) for i in ids_prioritarios if int(i) not in vistos]
            _BG_STATE["fila_prioritaria"] = novos + _BG_STATE["fila_prioritaria"]
        _BG_STATE["ativo"] = True
        _BG_STATE["falhas_consecutivas"] = 0
        _BG_STATE["ultimo_status"] = "Segundo plano ativo — enriquecendo base..."
        _BG_STATE["atualizado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")


def pausar_enriquecimento_es_bg():
    """Pausa o enriquecimento automático em segundo plano."""
    with _BG_LOCK:
        _BG_STATE["ativo"] = False
        _BG_STATE["ultimo_status"] = "Pausado manualmente pelo usuário."
        _BG_STATE["atualizado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")


def obter_status_enriquecimento_es(db, where_lista_sql="", where_lista_params=None, rotulo_lista=""):
    """Retorna progresso geral da base ES e progresso do filtro selecionado."""
    row = db.execute(
        """
        SELECT
            COUNT(*) AS total_ativas,
            SUM(CASE WHEN enriquecido_em IS NOT NULL AND TRIM(enriquecido_em) != '' THEN 1 ELSE 0 END) AS enriquecidas,
            SUM(CASE WHEN checado_cadastro_em IS NOT NULL AND TRIM(checado_cadastro_em) != '' THEN 1 ELSE 0 END) AS validadas_ok,
            SUM(CASE WHEN prioridade_bg = 1 AND (enriquecido_em IS NULL OR TRIM(enriquecido_em) = '') THEN 1 ELSE 0 END) AS prio_pendentes
        FROM empresas_es_prospeccao
        WHERE descartada_pre_filtro = 0
        """
    ).fetchone()

    total_ativas = int(row["total_ativas"] or 0) if row else 0
    enriquecidas = int(row["enriquecidas"] or 0) if row else 0
    validadas_ok = int(row["validadas_ok"] or 0) if row else 0
    prio_db = int(row["prio_pendentes"] or 0) if row else 0
    pendentes = max(0, total_ativas - enriquecidas)
    pct = round((enriquecidas / total_ativas) * 100, 1) if total_ativas > 0 else 0.0

    if where_lista_sql:
        row_lista = db.execute(
            f"""
            SELECT
                COUNT(*) AS lista_total,
                SUM(CASE WHEN enriquecido_em IS NOT NULL AND TRIM(enriquecido_em) != '' THEN 1 ELSE 0 END) AS lista_enriquecidas
            FROM empresas_es_prospeccao
            WHERE {where_lista_sql}
            """,
            where_lista_params or [],
        ).fetchone()
        lista_total = int(row_lista["lista_total"] or 0) if row_lista else 0
        lista_enriquecidas = int(row_lista["lista_enriquecidas"] or 0) if row_lista else 0
        lista_pendentes = max(0, lista_total - lista_enriquecidas)
        lista_pct = round((lista_enriquecidas / lista_total) * 100, 1) if lista_total > 0 else 0.0
        lista_rotulo = rotulo_lista or "Lista Selecionada (Filtro Atual)"
    else:
        lista_total = total_ativas
        lista_enriquecidas = enriquecidas
        lista_pendentes = pendentes
        lista_pct = pct
        lista_rotulo = "Lista Selecionada (Base Completa — sem filtro)"

    with _BG_LOCK:
        snap = dict(_BG_STATE)

    fila_prio_qtd = max(len(snap["fila_prioritaria"]), prio_db)
    etapa_atual = (
        "Fila Prioritária (Filtro Selecionado)"
        if fila_prio_qtd > 0 and snap["ativo"]
        else (snap.get("etapa_fila") or "Base Geral ES")
    )

    return {
        "ativo": snap["ativo"],
        "etapa_fila": etapa_atual,
        "total_ativas": total_ativas,
        "enriquecidas": enriquecidas,
        "validadas_ok": validadas_ok,
        "pendentes": pendentes,
        "percentual": pct,
        "elegiveis_total": total_ativas,
        "elegiveis_enriquecidas": enriquecidas,
        "elegiveis_pendentes": pendentes,
        "elegiveis_percentual": pct,
        "adiadas_total": 0,
        "lista_rotulo": lista_rotulo,
        "lista_total": lista_total,
        "lista_enriquecidas": lista_enriquecidas,
        "lista_pendentes": lista_pendentes,
        "lista_percentual": lista_pct,
        "fila_prioritaria_qtd": fila_prio_qtd,
        "processadas_sessao": snap["processadas_sessao"],
        "descartadas_sessao": snap["descartadas_sessao"],
        "ultima_empresa": snap["ultima_empresa"],
        "ultimo_status": snap["ultimo_status"],
        "atualizado_em": snap["atualizado_em"],
    }


# -------------------------------------------------------------------------
# MOTOR DE VARREDURA AUTOMÁTICA DE LICITAÇÕES EM SEGUNDO PLANO (BASE LOCAL PNCP)
# -------------------------------------------------------------------------

def _selecionar_lote_pncp_bg(conn, limite=900):
    """Seleciona até N empresas pendentes de checagem PNCP (ou vencidas há >7 dias)."""
    alvos = []
    with _PNCP_BG_LOCK:
        ids_prio = _PNCP_BG_STATE["fila_prioritaria"][:limite]
        if ids_prio:
            _PNCP_BG_STATE["fila_prioritaria"] = _PNCP_BG_STATE["fila_prioritaria"][len(ids_prio):]

    if ids_prio:
        placeholders = ",".join("?" for _ in ids_prio)
        rows = conn.execute(
            f"""
            SELECT id, cnpj, razao_social
            FROM empresas_es_prospeccao
            WHERE id IN ({placeholders})
              AND descartada_pre_filtro = 0
            """,
            ids_prio,
        ).fetchall()
        alvos.extend(rows)

    restante = max(0, limite - len(alvos))
    if restante > 0:
        ids_ja = {r["id"] for r in alvos}
        rows_pend = conn.execute(
            """
            SELECT id, cnpj, razao_social
            FROM empresas_es_prospeccao
            WHERE descartada_pre_filtro = 0
              AND checado_licitacao_em IS NULL
            ORDER BY eh_recente DESC, id ASC
            LIMIT ?
            """,
            (restante,),
        ).fetchall()
        for r in rows_pend:
            if r["id"] not in ids_ja:
                alvos.append(r)
                ids_ja.add(r["id"])

    # Continuidade: se não há pendentes novos, reavalia gradualmente registros com >7 dias
    if not alvos:
        corte_7d = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        alvos = conn.execute(
            """
            SELECT id, cnpj, razao_social
            FROM empresas_es_prospeccao
            WHERE descartada_pre_filtro = 0
              AND checado_licitacao_em < ?
            ORDER BY checado_licitacao_em ASC
            LIMIT ?
            """,
            (corte_7d, limite),
        ).fetchall()

    return alvos


def _loop_varredura_pncp_bg():
    """Varre em lotes de 100 CNPJs na base local `base_mercado_pncp.db` sem travar o CRM."""
    time.sleep(4)
    while True:
        with _PNCP_BG_LOCK:
            ativo = _PNCP_BG_STATE["ativo"]
            db_path = _PNCP_BG_STATE["db_path"]
            pncp_db_path = _PNCP_BG_STATE["pncp_db_path"]

        if not ativo or not db_path or not os.path.exists(db_path):
            time.sleep(3)
            continue

        if not _resolver_pncp_local_db_path(pncp_db_path):
            with _PNCP_BG_LOCK:
                _PNCP_BG_STATE["usando_base_local"] = False
                _PNCP_BG_STATE["ultimo_status"] = "Base local PNCP ainda não encontrada em instance/base_mercado_pncp.db."
                _PNCP_BG_STATE["atualizado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
            time.sleep(30)
            continue

        conn = None
        try:
            conn = sqlite3.connect(db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=30000")

            alvos = _selecionar_lote_pncp_bg(conn, limite=900)
            if not alvos:
                conn.close()
                with _PNCP_BG_LOCK:
                    _PNCP_BG_STATE["usando_base_local"] = True
                    _PNCP_BG_STATE["ultimo_status"] = "Base 100% verificada no PNCP local. Em vigia contínua."
                    _PNCP_BG_STATE["atualizado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
                time.sleep(60)
                continue

            cnpjs_lote = [limpar_cnpj(r["cnpj"]) for r in alvos]
            mapa_local = _consultar_lote_base_local_pncp(cnpjs_lote, pncp_db_path=pncp_db_path)
            if mapa_local is None:
                conn.close()
                time.sleep(10)
                continue

            com_lic_lote = 0
            ultima_emp = ""
            updates = []
            for r in alvos:
                c = limpar_cnpj(r["cnpj"])
                res = mapa_local.get(c)
                if not res:
                    continue
                if res.get("sinalizada"):
                    com_lic_lote += 1
                ultima_emp = r["razao_social"] or c
                updates.append(
                    (
                        1 if res.get("sinalizada") else 0,
                        int(res.get("total_contratos") or 0),
                        float(res.get("valor_total") or 0.0),
                        res.get("resumo") or "",
                        r["id"],
                    )
                )

            if updates:
                conn.executemany(
                    """
                    UPDATE empresas_es_prospeccao
                    SET atuacao_licitacao_sinalizada = ?,
                        total_contratos_pncp = ?,
                        valor_contratos_pncp = ?,
                        resumo_licitacao_pncp = ?,
                        checado_licitacao_em = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    updates,
                )
                conn.commit()

            conn.close()
            with _PNCP_BG_LOCK:
                _PNCP_BG_STATE["usando_base_local"] = True
                _PNCP_BG_STATE["processadas_sessao"] += len(updates)
                _PNCP_BG_STATE["com_licitacao_sessao"] += com_lic_lote
                _PNCP_BG_STATE["ultima_empresa"] = ultima_emp
                _PNCP_BG_STATE["ultimo_status"] = (
                    f"Varrendo licitações na base local PNCP ({len(updates)}/lote)..."
                )
                _PNCP_BG_STATE["atualizado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
            time.sleep(0.4)
        except Exception as exc:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass
            with _PNCP_BG_LOCK:
                _PNCP_BG_STATE["ultimo_status"] = f"Pausa breve na varredura PNCP: {str(exc)[:90]}"
                _PNCP_BG_STATE["atualizado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
            time.sleep(3)


def iniciar_worker_pncp_es(app):
    """Inicializa a thread daemon de varredura local de licitações junto com o Flask."""
    db_path = os.path.join(app.root_path, "instance", "database.db")
    pncp_db_path = os.path.join(app.root_path, "instance", "base_mercado_pncp.db")
    with _PNCP_BG_LOCK:
        _PNCP_BG_STATE["db_path"] = db_path
        _PNCP_BG_STATE["pncp_db_path"] = pncp_db_path
        if _PNCP_BG_STATE["thread_iniciada"]:
            return
        _PNCP_BG_STATE["thread_iniciada"] = True

    t = threading.Thread(
        target=_loop_varredura_pncp_bg,
        daemon=True,
        name="palmeira-es-pncp-local-bg",
    )
    t.start()


def iniciar_varredura_pncp_es_bg(db_path=None, pncp_db_path=None, ids_prioritarios=None):
    """Ativa/retoma a varredura automática de licitações no banco local PNCP."""
    with _PNCP_BG_LOCK:
        if db_path:
            _PNCP_BG_STATE["db_path"] = db_path
        if pncp_db_path:
            _PNCP_BG_STATE["pncp_db_path"] = pncp_db_path
        if ids_prioritarios:
            vistos = set(_PNCP_BG_STATE["fila_prioritaria"])
            novos = [int(i) for i in ids_prioritarios if int(i) not in vistos]
            _PNCP_BG_STATE["fila_prioritaria"] = novos + _PNCP_BG_STATE["fila_prioritaria"]
        _PNCP_BG_STATE["ativo"] = True
        _PNCP_BG_STATE["ultimo_status"] = "Varredura automática de licitações ativa (base local PNCP)."
        _PNCP_BG_STATE["atualizado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")


def pausar_varredura_pncp_es_bg():
    """Pausa a varredura automática de licitações em segundo plano."""
    with _PNCP_BG_LOCK:
        _PNCP_BG_STATE["ativo"] = False
        _PNCP_BG_STATE["ultimo_status"] = "Varredura automática de licitações pausada manualmente."
        _PNCP_BG_STATE["atualizado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")


def obter_status_varredura_pncp_es(db, where_lista_sql="", where_lista_params=None, rotulo_lista=""):
    """Retorna progresso da varredura de licitações (geral e do filtro atual)."""
    row = db.execute(
        """
        SELECT
            COUNT(*) AS total_ativas,
            SUM(CASE WHEN checado_licitacao_em IS NOT NULL AND TRIM(checado_licitacao_em) != '' THEN 1 ELSE 0 END) AS checadas,
            SUM(CASE WHEN atuacao_licitacao_sinalizada = 1 THEN 1 ELSE 0 END) AS com_licitacao
        FROM empresas_es_prospeccao
        WHERE descartada_pre_filtro = 0
        """
    ).fetchone()

    total_ativas = int(row["total_ativas"] or 0) if row else 0
    checadas = int(row["checadas"] or 0) if row else 0
    com_licitacao = int(row["com_licitacao"] or 0) if row else 0
    pendentes = max(0, total_ativas - checadas)
    pct = round((checadas / total_ativas) * 100, 1) if total_ativas > 0 else 0.0

    if where_lista_sql:
        row_l = db.execute(
            f"""
            SELECT
                COUNT(*) AS lista_total,
                SUM(CASE WHEN checado_licitacao_em IS NOT NULL AND TRIM(checado_licitacao_em) != '' THEN 1 ELSE 0 END) AS lista_checadas
            FROM empresas_es_prospeccao
            WHERE {where_lista_sql}
            """,
            where_lista_params or [],
        ).fetchone()
        lista_total = int(row_l["lista_total"] or 0) if row_l else 0
        lista_checadas = int(row_l["lista_checadas"] or 0) if row_l else 0
        lista_pendentes = max(0, lista_total - lista_checadas)
        lista_pct = round((lista_checadas / lista_total) * 100, 1) if lista_total > 0 else 0.0
        lista_rotulo = rotulo_lista or "Lista Selecionada (Filtro Atual)"
    else:
        lista_total = total_ativas
        lista_checadas = checadas
        lista_pendentes = pendentes
        lista_pct = pct
        lista_rotulo = "Base Completa ES"

    with _PNCP_BG_LOCK:
        snap = dict(_PNCP_BG_STATE)

    return {
        "ativo": snap["ativo"],
        "usando_base_local": snap["usando_base_local"],
        "total_ativas": total_ativas,
        "checadas": checadas,
        "com_licitacao": com_licitacao,
        "pendentes": pendentes,
        "percentual": pct,
        "lista_rotulo": lista_rotulo,
        "lista_total": lista_total,
        "lista_checadas": lista_checadas,
        "lista_pendentes": lista_pendentes,
        "lista_percentual": lista_pct,
        "processadas_sessao": snap["processadas_sessao"],
        "com_licitacao_sessao": snap["com_licitacao_sessao"],
        "ultima_empresa": snap["ultima_empresa"],
        "ultimo_status": snap["ultimo_status"],
        "atualizado_em": snap["atualizado_em"],
    }


def calcular_resumo_e_graficos_es(db):
    """Monta KPIs (com percentuais) e séries para gráficos no topo da página de Empresas ES."""
    linhas = db.execute(
        """
        SELECT municipio, natureza_juridica, porte_cadastro, porte_receita,
               atividade_principal, cnaes_secundarios, eh_recente,
               descartada_pre_filtro, atuacao_licitacao_sinalizada,
               proxima_consulta_15d, cliente_importado_id, temperatura,
               situacao_cadastral, regime_tributario, telefone_receita,
               telefone_complementar, email_receita, email_complementar,
               enriquecido_em
        FROM empresas_es_prospeccao
        """
    ).fetchall()

    agora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total_base = len(linhas)
    descartadas = sum(1 for r in linhas if int(r["descartada_pre_filtro"] or 0) == 1)
    ativas_triagem = total_base - descartadas

    recentes = 0
    pendencias_15d = 0
    sinalizadas_licitacao = 0
    importadas_clientes = 0
    com_telefone = 0
    com_email = 0
    com_pendencia_cadastral = descartadas
    enriquecidas = 0

    cnt_mun = Counter()
    cnt_regiao = Counter()
    cnt_nat = Counter()
    cnt_porte = Counter()
    cnt_seg = Counter()
    cnt_temp = Counter()
    cnt_regime = Counter()

    for r in linhas:
        if r["cliente_importado_id"]:
            importadas_clientes += 1

        if int(r["descartada_pre_filtro"] or 0) == 1:
            continue

        if int(r["eh_recente"] or 0) == 1:
            recentes += 1

        if not r["proxima_consulta_15d"] or str(r["proxima_consulta_15d"]) <= agora_str:
            pendencias_15d += 1

        if int(r["atuacao_licitacao_sinalizada"] or 0) == 1:
            sinalizadas_licitacao += 1

        if (r["enriquecido_em"] or "").strip():
            enriquecidas += 1

        tem_tel = bool((r["telefone_receita"] or "").strip() or (r["telefone_complementar"] or "").strip())
        tem_mail = bool((r["email_receita"] or "").strip() or (r["email_complementar"] or "").strip())
        if tem_tel:
            com_telefone += 1
        if tem_mail:
            com_email += 1

        sit_up = _normalizar_ascii(r["situacao_cadastral"])
        if (r["temperatura"] or "") == "Descartado" or (sit_up and sit_up not in ("ATIVA", "ATIVO")):
            com_pendencia_cadastral += 1

        mun = (r["municipio"] or "NÃO INFORMADO").strip()
        cnt_mun[mun] += 1
        cnt_regiao[obter_regiao_es_municipio(mun)] += 1

        nat = (r["natureza_juridica"] or "Não informada").strip()
        cnt_nat[nat] += 1

        porte = ((r["porte_receita"] or "").strip() or (r["porte_cadastro"] or "OUTROS").strip())
        cnt_porte[porte] += 1

        seg_base = identificar_segmento_atividade(
            r["atividade_principal"], r["cnaes_secundarios"]
        ).replace(" (CNAE Sec.)", "")
        cnt_seg[seg_base] += 1

        temp = (r["temperatura"] or "Possível cliente").strip()
        cnt_temp[temp] += 1

        reg_trib = (r["regime_tributario"] or "Não consultado").strip()
        cnt_regime[reg_trib] += 1

    def _serie_lista(counter_obj, top_n=8):
        return [{"nome": k, "total": v} for k, v in counter_obj.most_common(top_n)]

    pct_tel = round((com_telefone / ativas_triagem) * 100, 1) if ativas_triagem > 0 else 0.0
    pct_email = round((com_email / ativas_triagem) * 100, 1) if ativas_triagem > 0 else 0.0
    pct_pend = round((com_pendencia_cadastral / total_base) * 100, 1) if total_base > 0 else 0.0
    pct_enriq = round((enriquecidas / ativas_triagem) * 100, 1) if ativas_triagem > 0 else 0.0

    return {
        "total_base": total_base,
        "ativas_triagem": ativas_triagem,
        "descartadas_pre_filtro": descartadas,
        "recentes": recentes,
        "pendencias_15d": pendencias_15d,
        "sinalizadas_licitacao": sinalizadas_licitacao,
        "sinalizadas_pncp": sinalizadas_licitacao,
        "importadas_clientes": importadas_clientes,
        "com_telefone": com_telefone,
        "pct_telefone": pct_tel,
        "com_email": com_email,
        "pct_email": pct_email,
        "com_pendencia_cadastral": com_pendencia_cadastral,
        "pct_pendencia": pct_pend,
        "enriquecidas": enriquecidas,
        "pct_enriquecidas": pct_enriq,
        "por_municipio": _serie_lista(cnt_mun, 10),
        "por_regiao": _serie_lista(cnt_regiao, 6),
        "por_porte": _serie_lista(cnt_porte, 8),
        "por_temperatura": _serie_lista(cnt_temp, 6),
        "por_regime": _serie_lista(cnt_regime, 5),
        "por_segmento": _serie_lista(cnt_seg, 8),
        "por_natureza": _serie_lista(cnt_nat, 8),
    }