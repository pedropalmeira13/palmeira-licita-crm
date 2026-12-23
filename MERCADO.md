# Módulo MERCADO — Inteligência de Compras Públicas

Módulo integrado ao CRM **Palmeira Licita**, acessível pelo menu lateral em
**Mercado Público** (`/mercado`). Pesquisa produtos e serviços nas contratações
públicas brasileiras, monta um relatório independente por ano, consolida o
período, projeta o fechamento do ano e cruza o planejamento oficial (PCA).

---

## 1. Diagnóstico do CRM (arquitetura encontrada)

| Item | O que existe no projeto |
|---|---|
| Linguagem / framework | Python 3 + Flask 3 (`app.py` com `create_app()`) |
| Organização | `routes/` (blueprints), `servicos/` (regras), `templates/` (Jinja2), `static/` (CSS/JS), `instance/` (SQLite) |
| Banco | SQLite: `instance/database.db` (CRM), `instance/auth.db` (usuários), `instance/radar.db` (Radar) |
| Autenticação | Sessão Flask; `before_request` global exige login em toda rota interna |
| Identidade visual | `templates/base.html` + `static/css/style.css` — verde imperial `#0B2B22`, ouro `#C2A263`, marfim `#F8F6F0`, fontes Cinzel + Plus Jakarta Sans, sidebar com FontAwesome |
| Padrão de página | template herda de `base.html`, conteúdo no bloco `{% block content %}` |
| Python no CRM | serviços em `servicos/`, chamados pelos blueprints; já havia integração com APIs públicas (`servico_pncp.py`, `servicos/motor_buscas.py`) |
| Menu | `base.html` já apontava para `/mercado` — o módulo foi construído nessa rota, sem quebrar o link |

O módulo **não altera** nenhuma tabela existente e não substitui serviços do CRM:
usa um banco próprio (`instance/mercado.db`) e reaproveita a autenticação,
a sidebar, os estilos e a paleta.

---

## 2. Estrutura criada

```
servicos/mercado/
├── __init__.py
├── config_mercado.py     constantes, endpoints, mapeamentos de modalidade/UF, limites
├── cliente_api.py        HTTP com retentativa, backoff, cadência, paginação e telemetria
├── catalogo.py           espelho local do catálogo oficial + busca textual com ranking
├── coleta.py             coleta/normalização/mescla/deduplicação de um período anual
├── armazenamento.py      SQLite do módulo (catálogo, consultas, registros, PCA, log)
├── estatistica.py        indicadores, séries mensais, distribuições e rankings
├── previsao.py           previsão estatística (sazonalidade + tendência + cenários)
├── pca.py                Plano de Contratações Anual do PNCP (planejamento oficial)
├── oportunidades.py      ranking de oportunidades e análise comercial
├── consolidacao.py       painel geral multi-anual com deduplicação
├── localidades.py        municípios do IBGE (cache para o filtro geográfico)
├── graficos_svg.py       gráficos vetoriais do dossiê de impressão
├── dossie.py             montagem do dossiê A4 (dados + gráficos)
├── exportacao.py         CSV e Excel (.xlsx)
└── executor.py           execução em segundo plano, progresso, cancelamento e repetição

routes/routes_mercado.py  página + API JSON interna + dossiê
templates/mercado.html    página do módulo (herda base.html)
templates/mercado_dossie.html  dossiê A4 para impressão / PDF
static/css/mercado.css    estilos do módulo (tela e impressão)
static/js/mercado.js      controlador da interface (Chart.js)
```

Arquivos **alterados** existentes: `routes/routes_mercado.py` e
`templates/mercado.html` (substituídos pela versão completa do módulo).
Nenhum outro arquivo do CRM foi modificado.

---

## 3. Fontes oficiais utilizadas

Todas as consultas usam a API de Dados Abertos do Compras.gov.br e a API de
Consulta do PNCP. **Não há dado simulado** em nenhum indicador.

| Uso | Endpoint | Observações validadas |
|---|---|---|
| Catálogo de materiais (PDM) | `GET /modulo-material/3_consultarPdmMaterial` | 15.043 padrões; espelhado localmente |
| Catálogo de serviços (CATSERV) | `GET /modulo-servico/6_consultarItemServico` | 3.111 itens; espelhado localmente |
| Compras homologadas (material) | `GET /modulo-pesquisa-preco/1_consultarMaterial?tipo=codigoPdm&codigo=…` | item a item: órgão, UASG, UF, município, modalidade, fornecedor, CNPJ, quantidade, preço unitário |
| Compras homologadas (serviço) | `GET /modulo-pesquisa-preco/3_consultarServico?codigoItemCatalogo=…` | mesma estrutura |
| Contratações Lei 14.133/2021 | `GET /modulo-contratacoes/2_consultarItensContratacoes_PNCP_14133?codigoPdm=…&temResultado=true` | resultado homologado, situação e **número de controle PNCP** (link) |
| Planejamento (PCA) | `GET https://pncp.gov.br/api/consulta/v1/pca/?anoPca=…&codigoClassificacaoSuperior=…` | itens planejados por órgão/unidade para o próximo exercício |

### Validação cruzada de valores

O total de uma consulta real foi conferido contra a base agregada oficial que já
existia no projeto (`mercado_resumo.db`):

- código CATMAT `443732`, ano 2024 → **API: 2 registros / R$ 81.242,00**;
  **base agregada: 2 registros / R$ 81.242,00** — coincidência exata.

### Regras de requisição

- `tamanhoPagina` máximo **500** e mínimo **10** (validado; abaixo de 10 a API responde 400).
- Cadência mínima de 0,2 s entre requisições, retentativa com backoff para
  timeout/429/5xx.
- Teto por bloco: 8 páginas por fonte/código, 160 requisições e 150 s.
- Nenhuma autenticação é necessária; não há rate limit publicado.

---

## 4. Como a pesquisa funciona

1. **Tradução do termo** — o texto do usuário é normalizado (sem acentos, com
   redução a radical) e comparado com o catálogo oficial espelhado localmente.
   Cada correspondência vira um código CATMAT (PDM) ou CATSERV, exibido na tela
   para conferência — o usuário pode remover códigos antes de pesquisar.
   **Vários termos:** separe por vírgula (`compressor de ar, bomba centrifuga,
   oleo lubrificante`). Cada termo é traduzido separadamente e os códigos são
   somados — é o modo recomendado para cliente com mais de um CNAE.
2. **Blocos independentes por ano** — o ano vigente consulta de 1º de janeiro até
   a data do computador; os três anos anteriores consultam o ano-calendário
   completo (anos bissextos respeitados por construção: `date(ano, 12, 31)`).
3. **Duas fontes por bloco** — preços praticados (base principal, com geografia
   completa) e contratações PNCP (enriquecimento com link e situação). O
   cruzamento usa o identificador oficial do item (`idCompraItem`), o mesmo nas
   duas bases, e a mescla completa campos ausentes sem duplicar valores.
4. **Filtros** — UF, município e modalidade. Quando há **uma UF e um município**,
   o filtro vai para o servidor (consulta mais precisa); nos demais casos o
   recorte é aplicado sobre os dados retornados. A lista de municípios vem da
   API de Localidades do IBGE (5.571 municípios, em cache local).
5. **Apresentação** — cada ano tem KPIs, 6 gráficos, tabela com busca,
   ordenação, paginação, filtros e exportação, além de botão para repetir apenas
   aquele período.

### Dossiê em PDF

O botão **Dossiê / PDF** abre `/mercado/imprimir/<consulta>`: uma página A4
autônoma (sem o layout do CRM e sem JavaScript), com gráficos vetoriais,
pensada para **imprimir / salvar em PDF**. A impressão da tela interativa
não é recomendada — era ela que gerava PDF desconfigurado, porque o layout
responsivo é mais largo que a folha A4.

### Palavras-chave por cliente

O módulo aceita o conjunto de termos do cadastro do cliente
(`clientes.palavras_chave`), separados por vírgula. Exemplo para um cliente de
compressores, bombas e lubrificantes:

```
compressor de ar, ar comprimido, bomba centrifuga, bomba de vacuo,
oleo lubrificante, graxa, manutencao de compressores, manutencao de bombas
```

Regras práticas:

- o termo precisa casar com o nome do **PDM** (material) ou do **item de serviço**
  (CATSERV) — não é busca livre em texto corrido;
- termos com **verbo de serviço** (`manutenção`, `instalação`, `locação`,
  `prestação`…) só aceitam códigos cujo *nome* casa com o termo, evitando
  resultados de outro segmento;
- termos muito genéricos (`bomba`, `compressor`) trazem dezenas de padrões e
  podem diluir o resultado — prefira a variante específica;
- nomes que não existem no catálogo (`compressor parafuso`, `locação de bomba`)
  retornam zero; o sistema avisa e sugere revisar o termo.

---

## 5. Metodologia da previsão

Não é regra de três. Para o fechamento do ano vigente:

- **Sazonalidade empírica** — em cada ano completo calcula-se que fração do valor
  anual já havia sido contratada até a mesma data de referência; a média (e os
  quartis) dessa fração definem o "share de período".
- **Tendência** — 60% da variação do mesmo período (ano atual vs. anteriores)
  + 40% da taxa composta dos anos completos, limitada a −60%…+120%.
- **Cenários** — conservador (quartil superior de share, crescimento negativo),
  realista (share médio, tendência) e otimista (quartil inferior, crescimento
  acelerado). O crescimento incide **apenas sobre a parcela ainda não realizada**.
- **Confiança** — 0–100 calculada pelo número de anos completos e pelo
  coeficiente de variação dos shares; abaixo de 2 anos o modelo degrada para
  proporção simples e **declara a limitação na tela**.
- **Próximo ano** — quando o PCA do ano-alvo é localizado, ele é o **teto oficial**:
  o cenário otimista é o plano integral, o realista é o mínimo entre a tendência
  histórica e o plano. Sem PCA, a projeção é só estatística e isso é informado.

Toda a seção é marcada como estimativa, com aviso de que não garante contratação.

---

## 6. Banco de dados do módulo (`instance/mercado.db`)

| Tabela | Conteúdo |
|---|---|
| `catalogo_pdm` / `catalogo_servico` | espelho do catálogo oficial usado na busca textual |
| `consulta` | termo, filtros e status de cada pesquisa |
| `bloco` | estado, período, erro, registros e metadados de cada ano |
| `registro` | registros normalizados, com `UNIQUE (consulta_id, ano, chave)` (deduplicação) |
| `pca` | itens do Plano de Contratações Anual |
| `log_execucao` | rastreabilidade de cada etapa, erro e aviso |

Os resultados ficam gravados: reabrir a página e refazer a mesma consulta não
exige nova rodada completa de requisições.

---

## 7. Rotas HTTP do módulo

| Método | Rota | Função |
|---|---|---|
| GET | `/mercado` | página do módulo |
| GET | `/mercado/api/metadados` | períodos, regiões, modalidades, limites, fontes |
| GET | `/mercado/api/municipios?ufs=&q=` | autocomplete de municípios (IBGE) |
| GET | `/mercado/imprimir/<id>` | dossiê A4 para impressão / salvar em PDF |
| GET | `/mercado/api/catalogo/status` | estado do espelho do catálogo |
| POST | `/mercado/api/catalogo/sincronizar` | baixa/atualiza o catálogo oficial |
| GET | `/mercado/api/resolver?termo=` | traduz o termo em códigos oficiais |
| POST | `/mercado/api/pesquisar` | inicia a consulta dos quatro períodos |
| GET | `/mercado/api/status/<id>` | progresso por bloco |
| POST | `/mercado/api/cancelar/<id>` | cancela a consulta |
| POST | `/mercado/api/repetir/<id>/<ano>` | refaz apenas um bloco |
| GET | `/mercado/api/bloco/<id>/<ano>` | indicadores, gráficos e metadados do bloco |
| GET | `/mercado/api/tabela/<id>/<ano>` | tabela paginada (busca, ordenação, filtros) |
| GET | `/mercado/api/detalhe/<id>/<ano>?chave=` | detalhe de um registro |
| GET | `/mercado/api/consolidado/<id>` | painel geral multi-anual |
| GET | `/mercado/api/previsao/<id>` | previsão do ano e do próximo ano (PCA) |
| GET | `/mercado/api/oportunidades/<id>` | ranking e análise comercial |
| GET | `/mercado/api/pca/<id>` | itens do PCA coletados |
| GET | `/mercado/api/log/<id>` | rastreabilidade e log |
| GET | `/mercado/api/exportar/<id>/<ano>?formato=csv\|xlsx` | exportação (ano ou `consolidado`) |

Todas herdam a exigência de login do CRM.

---

## 8. Como executar

```powershell
# na pasta do CRM
pip install -r requirements.txt
python app.py
```

Acesse `http://127.0.0.1:5000`, faça login, e abra **Mercado Público** no menu.

O espelho do catálogo já foi baixado nesta instalação
(`instance/mercado.db`, 15.043 padrões de material + 3.111 serviços), então a
pesquisa funciona imediatamente. Se o arquivo for apagado, use o botão
**Sincronizar catálogo** (≈15 s, 38 requisições).

Validação rápida sem consumir a API oficial:

```powershell
python tests/test_mercado_smoke.py
```

### Dependências

Nenhuma nova biblioteca Python. O módulo usa apenas o que já está instalado:
`flask`, `requests` (e `openpyxl`, já presente no ambiente, para o Excel).
No navegador, `Chart.js` é carregado por CDN, como nas telas já existentes do CRM.
Se o CDN estiver indisponível, os gráficos mostram um aviso e as tabelas continuam
funcionando.

---

## 9. Limitações encontradas nas APIs oficiais (com evidência)

1. **Busca textual de catálogo não funciona na API** —
   `GET /modulo-material/4_consultarItemMaterial?descricaoItem=cadeira` retorna
   `totalRegistros = 0` para qualquer termo. *Solução:* espelho local do catálogo
   e busca textual própria (ranking por cobertura de termos, radical e
   especificidade).
2. **Itens de contratações PNCP (14133) instáveis** — consultas por período longo
   estouram timeout (60–90 s) de forma intermitente. *Solução:* a fonte é opcional,
   fatiada por mês, com timeout de 25 s, 1 tentativa e prazo de 25 s por bloco;
   quando falha, os dados de preços são preservados e o link PNCP pode faltar —
   o aviso aparece no bloco.
3. **PCA de materiais indisponível na API de Consulta** — a consulta por
   classificação superior de material (ex.: classe `7110`) responde
   **HTTP 500 após ~60 s**; a consulta por PDM responde 204 (sem dados) ou
   devolve itens de outro segmento por colisão de código. *Solução:* os itens são
   validados pelo nome da classificação e descartados quando não pertencem ao
   segmento; quando não há PCA, a tela exibe aviso explícito e o link do portal.
4. **Pregão eletrônico × presencial** — a base de preços praticados não separa os
   dois; o filtro de modalidade usa o grupo **Pregão** para ambos e a tela informa
   essa limitação.
5. **Link da contratação** — a base de preços praticados não traz o número de
   controle PNCP. O link só existe quando o registro é enriquecido pela fonte de
   contratações 14133; nos demais casos a coluna mostra “—”.
6. **Município** — não há filtro de município no servidor para a combinação de
   códigos usada; o filtro é aplicado sobre os dados retornados (campo de texto).

---

## 10. Testes executados (dados reais)

| Teste | Resultado |
|---|---|
| Pesquisa de termo único e de várias palavras | OK (`cadeira`, `cadeira escolar`, `material de limpeza`, `uniformes`, `veículos`) |
| Pesquisa Brasil inteiro / por UF | OK — filtro com uma UF é enviado ao servidor |
| Pesquisa por modalidade | OK — tabela só retorna o grupo selecionado |
| Quatro blocos independentes | OK — 2023, 2024, 2025 e 2026 coletados separadamente |
| Ano vigente limitado à data atual | OK — período 01/01/2026 a 26/11/2026 |
| Anos anteriores completos / bissexto | OK — 31/12 por construção (`date(ano,12,31)`) |
| Paginação da API | OK — até 500 registros/página, teto por bloco |
| Deduplicação | OK — 12 registros repetidos removidos entre anos/fontes |
| Conferência de valores | OK — soma da tabela = indicadores = consolidação |
| Exportação CSV e Excel | OK — CSV com BOM/`;`, XLSX com filtro e linha de TOTAL conferida |
| Repetir apenas um bloco | OK — demais anos preservados |
| Cancelamento | OK — blocos concluídos mantidos |
| Recuperação de falha de conexão | OK — retentativa com backoff; bloco marcado como parcial |
| Links PNCP | OK — `https://pncp.gov.br/app/editais/<controle>` responde 200 |
| Previsão | OK — três cenários ordenados, confiança e premissas exibidas |

---

## 11. Manutenção

- **Atualizar catálogo:** botão *Sincronizar catálogo* na página (ou
  `POST /mercado/api/catalogo/sincronizar`). Recomendado a cada 30 dias.
- **Reprocessar um ano:** botão *Repetir este ano* no cabeçalho do bloco.
- **Limpar histórico local:** remover `instance/mercado.db` (o catálogo será
  baixado novamente na próxima sincronização).
- **Logs:** tabela `log_execucao` e `GET /mercado/api/log/<id>`.
