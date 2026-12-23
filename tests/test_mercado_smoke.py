# -*- coding: utf-8 -*-
"""
Teste de fumaça do Módulo MERCADO (não consome a API oficial).

Verifica:
- renderização da página no padrão do CRM;
- endpoints de metadados e status do catálogo;
- tradução de termo em códigos oficiais (usa o espelho local);
- estrutura das rotas da API.

Execução:  python tests/test_mercado_smoke.py
"""

import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app import create_app  # noqa: E402

FALHAS = []


def checar(condicao, mensagem):
    status = 'OK  ' if condicao else 'FALHA'
    print('  [%s] %s' % (status, mensagem))
    if not condicao:
        FALHAS.append(mensagem)


def main():
    app = create_app()
    app.config['TESTING'] = True

    with app.test_client() as cliente:
        with cliente.session_transaction() as sessao:
            sessao['usuario_email'] = 'teste@local'
            sessao['usuario_nome'] = 'Teste'

        print('1) Página /mercado')
        resposta = cliente.get('/mercado')
        html = resposta.data.decode('utf-8', 'ignore')
        checar(resposta.status_code == 200, 'status 200')
        for marcador in ('PESQUISAR MERCADO', 'PAINEL GERAL', 'PREVISÃO DE MERCADO',
                         'OPORTUNIDADES COMERCIAIS', 'MERCADO_CFG', 'mercado.js', 'mercado.css'):
            checar(marcador in html, 'página contém "%s"' % marcador)
        checar('sidebar' in html, 'herda o layout do CRM (sidebar)')

        print('\n2) Metadados')
        resposta = cliente.get('/mercado/api/metadados')
        dados = resposta.get_json()
        checar(resposta.status_code == 200, 'status 200')
        checar(len(dados.get('periodos', {})) == 4, '4 períodos anuais configurados')
        checar(dados['periodos'][str(dados['ano_vigente'])]['fim'] <=
               __import__('datetime').date.today().isoformat(),
               'ano vigente limitado à data atual')
        checar(len(dados.get('ufs', [])) == 27, '27 UFs disponíveis')
        checar(len(dados.get('regioes', {})) == 5, '5 regiões disponíveis')
        checar(len(dados.get('fontes', [])) == 3, '3 fontes oficiais declaradas')

        print('\n3) Catálogo')
        status = cliente.get('/mercado/api/catalogo/status').get_json()
        print('     contagens:', status.get('contagens'))
        if status.get('pronto'):
            resposta = cliente.get('/mercado/api/resolver?termo=cadeira')
            dados = resposta.get_json()
            checar(resposta.status_code == 200, 'resolver responde 200')
            checar(bool(dados.get('material')), 'termo "cadeira" gera códigos de material')
            nomes = [c['nome'] for c in dados['material'][:3]]
            checar(any('CADEIRA' in (n or '').upper() for n in nomes),
                   'primeiro resultado é coerente (%s)' % (nomes[0] if nomes else '-'))
        else:
            print('     catálogo ainda não sincronizado — testes de busca textual ignorados')

        print('\n4) Rotas de API declaradas')
        rotas = {regra.rule for regra in app.url_map.iter_rules() if regra.rule.startswith('/mercado')}
        for esperada in ('/mercado', '/mercado/api/pesquisar', '/mercado/api/status/<consulta_id>',
                         '/mercado/api/bloco/<consulta_id>/<int:ano>',
                         '/mercado/api/tabela/<consulta_id>/<int:ano>',
                         '/mercado/api/consolidado/<consulta_id>',
                         '/mercado/api/previsao/<consulta_id>',
                         '/mercado/api/oportunidades/<consulta_id>',
                         '/mercado/api/exportar/<consulta_id>/<ano>',
                         '/mercado/api/municipios',
                         '/mercado/imprimir/<consulta_id>'):
            checar(esperada in rotas, 'rota %s registrada' % esperada)

        print('\n5) Municípios (IBGE)')
        resposta = cliente.get('/mercado/api/municipios?q=serra')
        dados = resposta.get_json() or {}
        lista = dados.get('municipios') or []
        checar(resposta.status_code == 200, 'autocomplete responde 200')
        checar(len(lista) > 0, 'retorna municípios para "serra" (%d)' % len(lista))
        if lista:
            checar(all('codigo' in item and 'uf' in item for item in lista),
                   'itens trazem código IBGE e UF (ex.: %s)' % lista[0].get('rotulo'))

        print('\n6) Proteção de acesso')
        with app.test_client() as anonimo:
            resposta = anonimo.get('/mercado')
            checar(resposta.status_code in (301, 302), 'exige login (redireciona)')

    print('\n%s' % ('TODOS OS TESTES PASSARAM' if not FALHAS else
                    '%d FALHA(S): %s' % (len(FALHAS), '; '.join(FALHAS))))
    return 0 if not FALHAS else 1


if __name__ == '__main__':
    sys.exit(main())
