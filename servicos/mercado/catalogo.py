# -*- coding: utf-8 -*-
"""
Catálogo oficial → tradução de palavra-chave em código CATMAT/CATSERV.

A API do Compras.gov.br não faz busca textual confiável no catálogo
(o parâmetro descricaoItem retorna zero registros — comportamento validado
em 26/11/2026). Por isso o módulo mantém um espelho local dos Padrões
Descritivos de Material (PDM) e dos itens de serviço, atualizado pela própria
API oficial, e executa a busca textual localmente com ranking de relevância.
"""

import logging
import math
import re
import threading
import unicodedata

from . import armazenamento as bd
from . import cliente_api
from . import config_mercado as cfg

logger = logging.getLogger('mercado.catalogo')

_SYNC_LOCK = threading.Lock()

# Palavras sem carga semântica para busca.
PALAVRAS_VAZIAS = {
    'de', 'da', 'do', 'das', 'dos', 'para', 'com', 'sem', 'em', 'por', 'ou', 'e',
    'a', 'o', 'as', 'os', 'um', 'uma', 'ao', 'aos', 'na', 'no', 'nas', 'nos',
}

# Palavras genéricas: só são descartadas quando existem outros termos úteis.
PALAVRAS_GENERICAS = {
    'material', 'materiais', 'servico', 'servicos', 'aquisicao', 'contratacao',
    'fornecimento', 'prestacao', 'diversos', 'diversas', 'geral', 'itens', 'item',
}

# Sufixos usados na redução ao radical (stemming leve de português).
SUFIXOS = (
    'mente', 'coes', 'cao', 'sao', 'oes', 'adores', 'ador', 'edores', 'ores',
    'ados', 'adas', 'ado', 'ada', 'icos', 'icas', 'ico', 'ica', 'ivos', 'ivas',
    'ivo', 'iva', 'istas', 'ista', 'ais', 'al', 'es', 'as', 'os', 's',
)

# Cobertura mínima para aceitar correspondência parcial do termo. Evita
# resultados espúrios quando apenas um dos termos casa com a classe.
COBERTURA_MINIMA_PARCIAL = 0.66

# Inícios de termo que indicam serviço. Nesses casos só aceitamos códigos cujo
# NOME casa com o termo — a classe costuma trazer itens de outro segmento
# (ex.: "manutenção de bombas" casando com "equipamento para riscos químicos").
VERBOS_SERVICO = {
    'manutencao', 'instalacao', 'locacao', 'prestacao', 'servico', 'servicos',
    'reforma', 'calibracao', 'assistencia', 'reparo', 'conserto', 'montagem',
    'desinstalacao', 'operacao', 'limpeza', 'vigilancia', 'treinamento',
}


def normalizar(texto):
    """Minúsculas, sem acentos, sem pontuação, espaços normalizados."""
    if not texto:
        return ''
    texto = unicodedata.normalize('NFKD', str(texto))
    texto = ''.join(c for c in texto if not unicodedata.combining(c))
    texto = texto.lower()
    texto = re.sub(r'[^a-z0-9]+', ' ', texto)
    return re.sub(r'\s+', ' ', texto).strip()


def radical(palavra):
    for sufixo in SUFIXOS:
        if len(palavra) - len(sufixo) >= 4 and palavra.endswith(sufixo):
            return palavra[:-len(sufixo)]
    return palavra


def tokenizar(termo):
    bruto = [t for t in normalizar(termo).split(' ') if t]
    uteis = [t for t in bruto if t not in PALAVRAS_VAZIAS and len(t) >= 2]
    sem_genericas = [t for t in uteis if t not in PALAVRAS_GENERICAS]
    return sem_genericas or uteis


def _casa(token, token_rad, palavra):
    """Compara um termo pesquisado com uma palavra do catálogo."""
    if palavra == token:
        return True
    if len(token) >= 4 and len(palavra) >= 4 and palavra.startswith(token):
        return True
    if len(token) >= 6 and len(palavra) >= 6 and token.startswith(palavra):
        return True
    rad_palavra = radical(palavra)
    if len(rad_palavra) < 4:
        return False
    if rad_palavra == token_rad:
        return True
    if len(token_rad) >= 5 and len(rad_palavra) >= 5:
        if rad_palavra.startswith(token_rad) or token_rad.startswith(rad_palavra):
            return True
    return False


def _preparar_termos(tokens):
    return [(t, radical(t)) for t in tokens]


def _pontuar(termos, textos):
    """
    termo  -> lista de (token, radical)
    textos -> (principal, apoio1, apoio2, ...) já normalizados
    """
    principal = textos[0] or ''
    apoio = ' '.join(t for t in textos[1:] if t)
    palavras_principal = set(principal.split(' '))
    palavras_apoio = set(apoio.split(' ')) - palavras_principal

    no_principal = 0
    no_total = 0
    for token, token_rad in termos:
        achou_principal = any(_casa(token, token_rad, p) for p in palavras_principal)
        if achou_principal:
            no_principal += 1
            no_total += 1
        elif any(_casa(token, token_rad, p) for p in palavras_apoio):
            no_total += 1

    total = len(termos) or 1
    cobertura = no_total / total
    cobertura_principal = no_principal / total

    score = 3.0 * cobertura + 2.0 * cobertura_principal
    if cobertura_principal == 1.0:
        score += 1.0
    # Prefere nomes curtos e específicos ("DIALISADOR" antes de
    # "AGULHA PARA DIALISADOR FISTULA").
    if principal:
        score += 0.8 / (len(palavras_principal) ** 0.5)
    # Penaliza quem só casou por classe/grupo.
    score -= 1.2 * (cobertura - cobertura_principal)
    return score, cobertura, cobertura_principal


# ---------------------------------------------------------------------------
# SINCRONIZAÇÃO DO ESPELHO
# ---------------------------------------------------------------------------
def catalogo_pronto():
    contagens = bd.catalogo_contagens()
    return contagens['pdms'] > 0 and contagens['servicos'] > 0


def sincronizar(forcar=False, ao_progresso=None, cancelado=None):
    """
    Baixa/atualiza o espelho local do catálogo pela API oficial.
    Custa ~38 requisições (31 páginas de PDM + 7 de serviços).
    """
    with _SYNC_LOCK:
        if not forcar and catalogo_pronto():
            return {'ok': True, 'reaproveitado': True, 'contagens': bd.catalogo_contagens(),
                    'atualizado_em': bd.meta_obter('catalogo_atualizado_em')}

        def progresso(etapa, dados):
            if ao_progresso:
                ao_progresso({'etapa': etapa, **dados})

        progresso('pdm', {'mensagem': 'Baixando Padrões Descritivos de Material (PDM)...'})
        resultado_pdm = cliente_api.cliente_compras.paginar(
            cfg.EP_PDM_MATERIAL, {'statusPdm': 'true'}, max_paginas=400,
            ao_pagina=lambda d: progresso('pdm', {'pagina': d['pagina'], 'paginas_totais': d['paginas_totais'],
                                                  'acumulado': d['acumulado']}),
            cancelado=cancelado)

        linhas_pdm = []
        for item in resultado_pdm['registros']:
            codigo = item.get('codigoPdm')
            if codigo is None:
                continue
            linhas_pdm.append((int(codigo), item.get('nomePdm'), item.get('codigoClasse'),
                               item.get('nomeClasse'), item.get('codigoGrupo'), item.get('nomeGrupo')))
        bd.salvar_pdm(linhas_pdm)

        progresso('servico', {'mensagem': 'Baixando catálogo de serviços (CATSERV)...'})
        resultado_servico = cliente_api.cliente_compras.paginar(
            cfg.EP_ITEM_SERVICO, {}, max_paginas=100,
            ao_pagina=lambda d: progresso('servico', {'pagina': d['pagina'], 'paginas_totais': d['paginas_totais'],
                                                      'acumulado': d['acumulado']}),
            cancelado=cancelado)

        linhas_servico = []
        for item in resultado_servico['registros']:
            codigo = item.get('codigoServico')
            if codigo is None:
                continue
            linhas_servico.append((int(codigo), item.get('nomeServico'), item.get('nomeSecao'),
                                   item.get('nomeDivisao'), item.get('nomeGrupo'), item.get('nomeClasse'),
                                   item.get('nomeSubclasse'), item.get('codigoClasse')))
        bd.salvar_servicos(linhas_servico)

        momento = bd.agora_iso()
        bd.meta_definir('catalogo_atualizado_em', momento)
        contagens = bd.catalogo_contagens()
        bd.registrar_log(None, 'Catálogo sincronizado', 'INFO',
                         'PDM=%d serviços=%d' % (contagens['pdms'], contagens['servicos']))
        return {'ok': True, 'reaproveitado': False, 'contagens': contagens,
                'atualizado_em': momento,
                'parcial': bool(resultado_pdm.get('parcial') or resultado_servico.get('parcial'))}


# ---------------------------------------------------------------------------
# BUSCA / RANKING
# ---------------------------------------------------------------------------
def _avaliar(termos, principal, apoio):
    score, cobertura, cob_principal = _pontuar(termos, [normalizar(principal)] + [normalizar(a) for a in apoio])
    return score, cobertura, cob_principal


def _resolver_interno(termo, lista_pdms, lista_servicos, max_material, max_servico):
    """
    Traduz UM termo em códigos oficiais usando as listas já carregadas.

    Retorna {'termo','tokens','material','servico','avisos','total_encontrado'}.
    """
    tokens = tokenizar(termo)
    termos = _preparar_termos(tokens)
    avisos = []
    termo_de_servico = bool(tokens) and tokens[0] in VERBOS_SERVICO

    if not tokens:
        return {'termo': termo, 'tokens': [], 'material': [], 'servico': [],
                'avisos': ['Informe ao menos uma palavra com 2 caracteres ou mais '
                           '(ex.: "cadeira", "ar condicionado").'],
                'total_encontrado': {'material': 0, 'servico': 0}}

    # ---------------- Materiais (PDM) ----------------
    completos, parciais = [], []
    for pdm in lista_pdms:
        score, cobertura, cob_principal = _avaliar(
            termos, pdm.get('nome_pdm'), [pdm.get('nome_classe'), pdm.get('nome_grupo')])
        if cobertura < 1.0:
            if cobertura >= COBERTURA_MINIMA_PARCIAL:
                parciais.append((score, cobertura, cob_principal, pdm))
            continue
        completos.append((score, cobertura, cob_principal, pdm))

    aviso_parcial = None
    candidatos = completos
    if termo_de_servico:
        # Termo de serviço: material só entra se o NOME casar com o termo.
        candidatos = [c for c in completos if c[2] == 1.0]
    elif len(completos) < 2 and parciais:
        # Ordena os parciais por cobertura antes da pontuação.
        parciais.sort(key=lambda x: (-x[1], -x[2], -x[0]))
        candidatos = [(s * 0.65, c, cp, p) for s, c, cp, p in parciais]
        aviso_parcial = ('Nenhum padrão de material continha todos os termos; '
                         'foram usados códigos com correspondência parcial.')

    candidatos.sort(key=lambda x: (-x[0], -x[2], len(normalizar(x[3].get('nome_pdm'))), x[3].get('codigo_pdm')))
    materiais = []
    for score, cobertura, cob_principal, pdm in candidatos[:max_material]:
        materiais.append({
            'tipo': 'Material',
            'codigo': int(pdm['codigo_pdm']),
            'nome': pdm.get('nome_pdm'),
            'classe_codigo': pdm.get('codigo_classe'),
            'classe': pdm.get('nome_classe'),
            'grupo': pdm.get('nome_grupo'),
            'score': round(score, 3),
            'cobertura': round(cobertura, 2),
            'no_nome': cob_principal == 1.0,
            'motivo': ('termos no nome do padrão' if cob_principal == 1.0
                       else 'termos na classe/grupo do padrão'),
        })

    if aviso_parcial:
        avisos.append(aviso_parcial)
    if len(candidatos) > max_material:
        avisos.append('%d padrões de material atendem ao termo; usando os %d mais relevantes. '
                      'Refine a pesquisa para maior precisão.' % (len(candidatos), max_material))

    # ---------------- Serviços (CATSERV) ----------------
    completos_s, parciais_s = [], []
    for servico in lista_servicos:
        score, cobertura, cob_principal = _avaliar(
            termos, servico.get('nome_servico'),
            [servico.get('nome_classe'), servico.get('nome_grupo'),
             servico.get('nome_divisao'), servico.get('nome_secao')])
        if cobertura < 1.0:
            if cobertura >= COBERTURA_MINIMA_PARCIAL:
                parciais_s.append((score, cobertura, cob_principal, servico))
            continue
        completos_s.append((score, cobertura, cob_principal, servico))

    candidatos_s = completos_s
    if termo_de_servico:
        # Serviço: exige que o NOME do serviço case com o termo pesquisado.
        candidatos_s = [c for c in completos_s if c[2] == 1.0]
    elif len(completos_s) < 2 and parciais_s:
        parciais_s.sort(key=lambda x: (-x[1], -x[2], -x[0]))
        candidatos_s = [(s * 0.65, c, cp, p) for s, c, cp, p in parciais_s]

    candidatos_s.sort(key=lambda x: (-x[0], -x[2], len(normalizar(x[3].get('nome_servico'))),
                                     x[3].get('codigo_servico')))
    servicos = []
    for score, cobertura, cob_principal, servico in candidatos_s[:max_servico]:
        servicos.append({
            'tipo': 'Serviço',
            'codigo': int(servico['codigo_servico']),
            'nome': servico.get('nome_servico'),
            'classe_codigo': servico.get('codigo_classe'),
            'classe': servico.get('nome_classe') or servico.get('nome_grupo'),
            'grupo': servico.get('nome_grupo'),
            'score': round(score, 3),
            'cobertura': round(cobertura, 2),
            'no_nome': cob_principal == 1.0,
            'motivo': ('termos no nome do serviço' if cob_principal == 1.0
                       else 'termos na classe/grupo do serviço'),
        })

    if len(candidatos_s) > max_servico:
        avisos.append('%d serviços atendem ao termo; usando os %d mais relevantes. '
                      'Refine a pesquisa para maior precisão.' % (len(candidatos_s), max_servico))

    if not materiais and not servicos:
        avisos.append('Nenhum item do catálogo oficial corresponde ao termo pesquisado. '
                      'Tente sinônimos (ex.: "condicionador de ar" em vez de "ar-condicionado").')

    return {'termo': termo, 'tokens': tokens, 'material': materiais, 'servico': servicos,
            'avisos': avisos,
            'total_encontrado': {'material': len(candidatos), 'servico': len(candidatos_s)}}


# Separadores aceitos entre termos de uma mesma pesquisa.
SEPARADORES_TERMOS = re.compile(r'[;|\n\r]+|,(?![0-9])')


def dividir_termos(entrada):
    """
    Separa uma expressão composta em termos independentes.

    Aceita vírgula, ponto e vírgula, barra vertical e quebra de linha.
    Vírgula seguida de número é preservada (ex.: "óleo 15w40,25").
    """
    if not entrada:
        return []
    partes = SEPARADORES_TERMOS.split(str(entrada))
    termos = []
    for parte in partes:
        limpo = re.sub(r'\s+', ' ', parte or '').strip(' -')
        if len(limpo) >= 2 and limpo not in termos:
            termos.append(limpo)
    return termos


def resolver_varios(entrada, max_material=None, max_servico=None):
    """
    Traduz uma expressão com UM OU VÁRIOS termos.

    Cada termo é resolvido separadamente (o catálogo oficial é pesquisado
    termo a termo) e os códigos são unidos sem repetição, respeitando o teto
    global. É o modo usado quando o cliente tem mais de um CNAE/linha de
    produto — ex.: "compressor de ar, bomba centrífuga, óleo lubrificante".

    Retorna {'termo','termos','material','servico','avisos','total_encontrado'}
    """
    termos = dividir_termos(entrada) or ([entrada.strip()] if entrada else [])
    multi = len(termos) > 1
    max_material = max_material or (cfg.MAX_CODIGOS_MATERIAL_MULTI if multi else cfg.MAX_CODIGOS_MATERIAL)
    max_servico = max_servico or (cfg.MAX_CODIGOS_SERVICO_MULTI if multi else cfg.MAX_CODIGOS_SERVICO)

    if not catalogo_pronto():
        return {'termo': entrada, 'termos': [], 'material': [], 'servico': [],
                'avisos': ['O catálogo oficial ainda não foi sincronizado. '
                           'Use "Sincronizar catálogo" e repita a pesquisa.'],
                'total_encontrado': {'material': 0, 'servico': 0}}

    lista_pdms = bd.catalogo_pdms()
    lista_servicos = bd.catalogo_servicos()

    # Cota por termo para que um termo genérico não consuma todos os códigos.
    if multi:
        cota_material = max(2, math.ceil(max_material / max(1, len(termos))))
        cota_servico = max(1, math.ceil(max_servico / max(1, len(termos))))
    else:
        cota_material, cota_servico = max_material, max_servico

    material_final, servico_final = [], []
    vistos = set()
    detalhes = []
    avisos = []

    for termo in termos:
        resultado = _resolver_interno(termo, lista_pdms, lista_servicos, cota_material, cota_servico)
        material_termo, servico_termo = [], []
        for candidato in resultado['material']:
            chave = ('Material', candidato['codigo'])
            if chave in vistos or len(material_final) >= max_material:
                continue
            vistos.add(chave)
            candidato['termo'] = termo
            material_final.append(candidato)
            material_termo.append(candidato)
        for candidato in resultado['servico']:
            chave = ('Serviço', candidato['codigo'])
            if chave in vistos or len(servico_final) >= max_servico:
                continue
            vistos.add(chave)
            candidato['termo'] = termo
            servico_final.append(candidato)
            servico_termo.append(candidato)

        detalhes.append({
            'termo': termo,
            'tokens': resultado['tokens'],
            'material': material_termo,
            'servico': servico_termo,
            'universo': resultado.get('total_encontrado'),
            'avisos': resultado['avisos'],
        })
        if not material_termo and not servico_termo:
            avisos.append('O termo "%s" não encontrou item correspondente no catálogo oficial.' % termo)

    if multi:
        avisos.append('Pesquisa com %d termo(s): cada um foi traduzido separadamente e os códigos '
                      'foram somados (limite de %d materiais e %d serviços).'
                      % (len(termos), max_material, max_servico))

    return {
        'termo': entrada,
        'termos': detalhes,
        'tokens': [t for d in detalhes for t in d['tokens']],
        'material': material_final,
        'servico': servico_final,
        'avisos': avisos,
        'total_encontrado': {
            'material': sum(d['universo']['material'] for d in detalhes if d['universo']),
            'servico': sum(d['universo']['servico'] for d in detalhes if d['universo']),
        },
    }


def resolver(termo, max_material=None, max_servico=None):
    """
    Traduz a palavra-chave em códigos oficiais (PDM de material e item de serviço).

    Compatível com chamadas de termo único; expressões com vírgula ou ponto e
    vírgula são tratadas por resolver_varios().
    """
    return resolver_varios(termo, max_material, max_servico)


def resolver_por_codigos(tipo, codigos):
    """Reidrata nomes de códigos informados manualmente pelo usuário."""
    if tipo == 'Material':
        mapa = {int(p['codigo_pdm']): p for p in bd.catalogo_pdms()}
    else:
        mapa = {int(s['codigo_servico']): s for s in bd.catalogo_servicos()}

    saida = []
    for codigo in codigos:
        try:
            codigo = int(codigo)
        except (TypeError, ValueError):
            continue
        item = mapa.get(codigo)
        if not item:
            continue
        if tipo == 'Material':
            saida.append({'tipo': 'Material', 'codigo': codigo, 'nome': item.get('nome_pdm'),
                          'classe_codigo': item.get('codigo_classe'), 'classe': item.get('nome_classe'),
                          'grupo': item.get('nome_grupo'), 'score': 1.0, 'cobertura': 1.0,
                          'no_nome': True, 'motivo': 'código informado manualmente'})
        else:
            saida.append({'tipo': 'Serviço', 'codigo': codigo, 'nome': item.get('nome_servico'),
                          'classe_codigo': item.get('codigo_classe'),
                          'classe': item.get('nome_classe') or item.get('nome_grupo'),
                          'grupo': item.get('nome_grupo'), 'score': 1.0, 'cobertura': 1.0,
                          'no_nome': True, 'motivo': 'código informado manualmente'})
    return saida
