/* ==========================================================================
   Módulo MERCADO — controlador da interface
   Conversa com /mercado/api/* e desenha blocos anuais, painel geral,
   previsão, oportunidades e tabela detalhada.
   ========================================================================== */
(function () {
  'use strict';

  var CFG = window.MERCADO_CFG || {};
  var CORES_ANO = ['#0B2B22', '#1F4D3D', '#2E6B55', '#7A5C2E'];
  var CORES_GRAFICO = ['#0B2B22', '#C2A263', '#2E6B55', '#E5CFA0', '#1F4D3D',
                         '#9A7B2E', '#46806A', '#D9C79A', '#123B2E', '#B08D4B'];
  var MESES = ['Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun', 'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez'];

  var estado = {
    consultaId: null,
    termo: '',
    codigos: [],
    termos: [],
    municipios: [],
    periodos: {},
    blocosRenderizados: {},
    dadosBlocos: {},
    charts: {},
    tabelas: {},
    polling: null,
    concluido: false,
    tempoInicio: null
  };

  /* ------------------------------ utilidades ------------------------------ */
  function $(sel, raiz) { return (raiz || document).querySelector(sel); }
  function $$(sel, raiz) { return Array.prototype.slice.call((raiz || document).querySelectorAll(sel)); }

  function esc(valor) {
    if (valor === null || valor === undefined) return '';
    return String(valor).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function brl(valor) {
    var numero = Number(valor || 0);
    return numero.toLocaleString('pt-BR', { style: 'currency', currency: 'BRL', maximumFractionDigits: 2 });
  }

  function brlCurto(valor) {
    var numero = Number(valor || 0);
    if (Math.abs(numero) >= 1e9) return 'R$ ' + (numero / 1e9).toLocaleString('pt-BR', { maximumFractionDigits: 2 }) + ' Bi';
    if (Math.abs(numero) >= 1e6) return 'R$ ' + (numero / 1e6).toLocaleString('pt-BR', { maximumFractionDigits: 2 }) + ' M';
    if (Math.abs(numero) >= 1e3) return 'R$ ' + (numero / 1e3).toLocaleString('pt-BR', { maximumFractionDigits: 1 }) + ' mil';
    return brl(numero);
  }

  function num(valor, dec) {
    var numero = Number(valor || 0);
    return numero.toLocaleString('pt-BR', { maximumFractionDigits: dec === undefined ? 0 : dec });
  }

  function pct(valor) {
    if (valor === null || valor === undefined) return '—';
    return Number(valor).toLocaleString('pt-BR', { maximumFractionDigits: 2 }) + '%';
  }

  function dataBR(iso) {
    if (!iso || iso.length < 10) return '—';
    return iso.substr(8, 2) + '/' + iso.substr(5, 2) + '/' + iso.substr(0, 4);
  }

  function fetchJSON(url, opcoes) {
    return fetch(url, opcoes).then(function (resposta) {
      var ct = (resposta.headers && resposta.headers.get('content-type')) || '';
      return resposta.text().then(function (texto) {
        var corpo = {};
        if (texto) {
          try { corpo = JSON.parse(texto); } catch (e) { corpo = {}; }
        }
        if (!resposta.ok) {
          var msgPadrao = 'Falha na requisição (' + resposta.status + ')';
          if (ct.indexOf('application/json') === -1 && texto.indexOf('<!DOCTYPE') !== -1) {
            msgPadrao = 'Sessão expirada ou página redirecionada (' + resposta.status + '). Atualize a página e faça login novamente.';
          }
          var mensagem = corpo.erro || corpo.message || msgPadrao;
          throw new Error(mensagem);
        }
        return corpo;
      });
    });
  }

  function statusRotulo(status) {
    var mapa = {
      aguardando: 'Aguardando', consultando: 'Consultando', processando: 'Processando',
      concluido: 'Concluído', parcial: 'Concluído parcialmente', erro: 'Erro na consulta',
      cancelado: 'Cancelado', sem_dados: 'Sem dados'
    };
    return mapa[status] || status;
  }

  function classeStatus(status) { return 'mk-status mk-status-' + (status || 'aguardando'); }

  function aviso(tipo, html) {
    var alvo = $('#mk-avisos-topo');
    if (!alvo) return;
    alvo.innerHTML = '<div class="mk-alerta mk-alerta-' + tipo + '"><i class="fa-solid fa-circle-info"></i><div>' + html + '</div></div>';
  }

  function limparAviso() {
    var alvo = $('#mk-avisos-topo');
    if (alvo) alvo.innerHTML = '';
  }

  /* ------------------------------- gráficos ------------------------------- */
  function semChart(container) {
    if (typeof Chart === 'undefined') {
      if (container && !container.querySelector('.mk-sem-chart')) {
        container.innerHTML = '<div class="mk-sem-chart mk-mini" style="padding:20px;text-align:center">' +
          'Biblioteca de gráficos indisponível (sem conexão com o CDN). ' +
          'Os dados continuam disponíveis nas tabelas.</div>';
      }
      return true;
    }
    return false;
  }

  function desenharGrafico(idCanvas, configuracao) {
    var canvas = document.getElementById(idCanvas);
    if (!canvas) return;
    var container = canvas.parentNode;
    if (semChart(container)) return;
    if (estado.charts[idCanvas]) {
      estado.charts[idCanvas].destroy();
      delete estado.charts[idCanvas];
    }
    if (canvas.parentNode.querySelector('.mk-sem-chart')) { return; }
    try {
      estado.charts[idCanvas] = new Chart(canvas.getContext('2d'), configuracao);
    } catch (erro) {
      console.error('Falha ao desenhar gráfico', idCanvas, erro);
    }
  }

  function eixoValor(escuro) {
    var cor = escuro ? '#9FB3C8' : '#64748B';
    return {
      beginAtZero: true,
      grid: { color: escuro ? 'rgba(255,255,255,0.08)' : 'rgba(15,23,42,0.06)' },
      ticks: {
        color: cor,
        callback: function (valor) {
          var v = Number(valor || 0);
          if (v === 0) return 'R$ 0';
          if (Math.abs(v) >= 1e9) return 'R$ ' + (v / 1e9).toLocaleString('pt-BR', { maximumFractionDigits: 1 }) + ' Bi';
          if (Math.abs(v) >= 1e6) return 'R$ ' + (v / 1e6).toLocaleString('pt-BR', { maximumFractionDigits: 1 }) + ' M';
          if (Math.abs(v) >= 1e3) return 'R$ ' + (v / 1e3).toLocaleString('pt-BR', { maximumFractionDigits: 0 }) + ' mil';
          return 'R$ ' + v.toLocaleString('pt-BR', { maximumFractionDigits: 0 });
        }
      }
    };
  }

  function eixoCategoria(escuro, rotate) {
    return {
      grid: { display: false },
      ticks: {
        color: escuro ? '#9FB3C8' : '#64748B',
        maxRotation: rotate ? 60 : 0,
        autoSkip: false,
        font: { size: 10 }
      }
    };
  }

  /* --------------------------- seleção de filtros ------------------------- */
  function ufsSelecionadas() {
    return $$('#ufs-grid input:checked').map(function (input) { return input.value; });
  }

  function atualizarResumoUfs() {
    var selecionadas = ufsSelecionadas();
    var resumo = $('#ufs-resumo');
    if (!resumo) return;
    resumo.textContent = selecionadas.length === 0 ? '(todos)'
      : '(' + selecionadas.length + ' selecionado' + (selecionadas.length > 1 ? 's' : '') + ')';
  }

  function sincronizarChipsRegiao() {
    var selecionadas = ufsSelecionadas();
    $$('#chips-regiao .mk-chip').forEach(function (chip) {
      var regiao = chip.dataset.regiao;
      if (regiao === 'Brasil') {
        chip.classList.toggle('ativo', selecionadas.length === 0);
        return;
      }
      var ufsRegiao = (CFG.regioes || {})[regiao] || [];
      var todas = ufsRegiao.length > 0 && ufsRegiao.every(function (uf) {
        return selecionadas.indexOf(uf) !== -1;
      });
      chip.classList.toggle('ativo', todas);
    });
  }

  function modalidadesSelecionadas() {
    return $$('#chips-modalidade .mk-chip.ativo')
      .map(function (chip) { return chip.dataset.modalidade; })
      .filter(function (valor) { return valor && valor !== '__todas__'; });
  }

  /* --------------------------- municípios (IBGE) -------------------------- */
  function renderizarMunicipios() {
    var container = $('#municipios-selecionados');
    if (!container) return;
    if (!estado.municipios.length) {
      container.innerHTML = '';
      return;
    }
    container.innerHTML = estado.municipios.map(function (municipio) {
      return '<span class="mk-chip-municipio">' + esc(municipio.nome) + ' / ' + esc(municipio.uf) +
        '<button type="button" data-codigo="' + esc(municipio.codigo) + '" title="Remover">&times;</button></span>';
    }).join('');
    container.querySelectorAll('button').forEach(function (botao) {
      botao.addEventListener('click', function () {
        var codigo = parseInt(botao.dataset.codigo, 10);
        estado.municipios = estado.municipios.filter(function (m) {
          return Number(m.codigo) !== codigo;
        });
        renderizarMunicipios();
      });
    });
  }

  function buscarMunicipios(termo) {
    var caixa = $('#municipio-sugestoes');
    if (!caixa) return;
    var ufs = ufsSelecionadas().join(',');
    fetchJSON('/mercado/api/municipios?q=' + encodeURIComponent(termo || '') +
              '&ufs=' + encodeURIComponent(ufs) + '&limite=30')
      .then(function (dados) {
        var lista = (dados.municipios || []).filter(function (municipio) {
          return !estado.municipios.some(function (selecionado) {
            return Number(selecionado.codigo) === Number(municipio.codigo);
          });
        });
        if (!lista.length) {
          caixa.innerHTML = '<div class="mk-sugestao">Nenhum município encontrado' +
            (ufs ? ' nos estados selecionados.' : '.') + '</div>';
        } else {
          caixa.innerHTML = lista.map(function (municipio) {
            return '<div class="mk-sugestao" data-codigo="' + esc(municipio.codigo) +
              '" data-nome="' + esc(municipio.nome) + '" data-uf="' + esc(municipio.uf) + '">' +
              '<span>' + esc(municipio.nome) + '</span><small>' + esc(municipio.uf) + '</small></div>';
          }).join('');
          caixa.querySelectorAll('.mk-sugestao[data-codigo]').forEach(function (item) {
            item.addEventListener('click', function () {
              estado.municipios.push({
                codigo: parseInt(item.dataset.codigo, 10),
                nome: item.dataset.nome,
                uf: item.dataset.uf
              });
              renderizarMunicipios();
              caixa.hidden = true;
              var campo = $('#municipio-busca');
              if (campo) campo.value = '';
            });
          });
        }
        caixa.hidden = false;
      }).catch(function (erro) {
        caixa.innerHTML = '<div class="mk-sugestao">Falha ao carregar municípios.</div>';
        caixa.hidden = false;
        console.error(erro);
      });
  }

  /* -------------------------------- eventos ------------------------------- */
  function ligarEventos() {
    var chipsRegiao = $('#chips-regiao');
    if (chipsRegiao) {
      chipsRegiao.addEventListener('click', function (evento) {
        var chip = evento.target.closest('.mk-chip');
        if (!chip) return;
        var regiao = chip.dataset.regiao;
        if (regiao === 'Brasil') {
          $$('#ufs-grid input').forEach(function (i) { i.checked = false; });
        } else {
          var ufs = (CFG.regioes || {})[regiao] || [];
          var todosMarcados = ufs.every(function (uf) {
            var input = $('#ufs-grid input[value="' + uf + '"]');
            return input && input.checked;
          });
          ufs.forEach(function (uf) {
            var input = $('#ufs-grid input[value="' + uf + '"]');
            if (input) input.checked = !todosMarcados;
          });
        }
        atualizarResumoUfs();
        sincronizarChipsRegiao();
      });
    }

    var ufsGrid = $('#ufs-grid');
    if (ufsGrid) {
      ufsGrid.addEventListener('change', function () {
        atualizarResumoUfs();
        sincronizarChipsRegiao();
        var selecionadas = ufsSelecionadas();
        if (selecionadas.length) {
          estado.municipios = estado.municipios.filter(function (municipio) {
            return selecionadas.indexOf(municipio.uf) !== -1;
          });
          renderizarMunicipios();
        }
        var caixa = $('#municipio-sugestoes');
        if (caixa) caixa.hidden = true;
      });
    }

    var btnLimparUfs = $('#btn-limpar-ufs');
    if (btnLimparUfs) {
      btnLimparUfs.addEventListener('click', function () {
        $$('#ufs-grid input').forEach(function (i) { i.checked = false; });
        atualizarResumoUfs();
        sincronizarChipsRegiao();
        estado.municipios = [];
        renderizarMunicipios();
      });
    }

    var campoMunicipio = $('#municipio-busca');
    if (campoMunicipio) {
      var timeoutMunicipio = null;
      campoMunicipio.addEventListener('input', function () {
        clearTimeout(timeoutMunicipio);
        var termo = campoMunicipio.value.trim();
        timeoutMunicipio = setTimeout(function () { buscarMunicipios(termo); }, 320);
      });
      campoMunicipio.addEventListener('focus', function () {
        buscarMunicipios(campoMunicipio.value.trim());
      });
    }
    document.addEventListener('click', function (evento) {
      var caixa = $('#municipio-sugestoes');
      if (!caixa || caixa.hidden) return;
      if (!evento.target.closest('.mk-autocomplete')) {
        caixa.hidden = true;
      }
    });

    var chipsModal = $('#chips-modalidade');
    if (chipsModal) {
      chipsModal.addEventListener('click', function (evento) {
        var chip = evento.target.closest('.mk-chip');
        if (!chip) return;
        if (chip.dataset.modalidade === '__todas__') {
          $$('#chips-modalidade .mk-chip').forEach(function (c) { c.classList.remove('ativo'); });
          chip.classList.add('ativo');
          return;
        }
        chip.classList.toggle('ativo');
        var alguma = $$('#chips-modalidade .mk-chip.ativo').filter(function (c) {
          return c.dataset.modalidade !== '__todas__';
        }).length > 0;
        var todas = $('#chips-modalidade .mk-chip[data-modalidade="__todas__"]');
        if (todas) todas.classList.toggle('ativo', !alguma);
      });
    }

    var prefill = $('#cliente-prefill');
    var boxSegmento = $('#box-segmento-cliente');
    var selectSegmento = $('#cliente-segmento');
    var boxTermos = $('#box-termos-segmento');
    var chipsTermos = $('#chips-termos-segmento');

    function selecionarTermoChip(termo, botaoAtivo) {
      if (!termo) return;
      if (chipsTermos) {
        chipsTermos.querySelectorAll('.mk-chip').forEach(function (b) {
          b.classList.remove('ativo');
        });
      }
      if (botaoAtivo) botaoAtivo.classList.add('ativo');
      $('#termo').value = termo;
    }

    function renderizarTermosSegmento(termosTexto) {
      if (!boxTermos || !chipsTermos) return;
      var lista = (termosTexto || '').split(',').map(function (t) {
        return t.trim();
      }).filter(Boolean);

      if (!lista.length) {
        boxTermos.hidden = true;
        chipsTermos.innerHTML = '';
        return;
      }

      var html = lista.map(function (t, idx) {
        return '<button type="button" class="mk-chip' + (idx === 0 ? ' ativo' : '') +
          '" data-termo="' + esc(t) + '">' + esc(t) + '</button>';
      }).join('');

      if (lista.length > 1) {
        html += '<button type="button" class="mk-chip" data-termo="' + esc(lista.join(', ')) +
          '" title="Soma todos os termos deste segmento (pode ser mais lento)">Todos (' + lista.length + ')</button>';
      }

      chipsTermos.innerHTML = html;
      boxTermos.hidden = false;

      chipsTermos.querySelectorAll('.mk-chip').forEach(function (btn) {
        btn.addEventListener('click', function () {
          selecionarTermoChip(btn.dataset.termo, btn);
        });
      });

      $('#termo').value = lista[0];
    }

    function aplicarSegmentoSelecionado() {
      if (!selectSegmento) return;
      var opcao = selectSegmento.options[selectSegmento.selectedIndex];
      if (!opcao || !opcao.value) return;
      renderizarTermosSegmento(opcao.dataset.termos || '');
    }

    if (selectSegmento) {
      selectSegmento.addEventListener('change', aplicarSegmentoSelecionado);
    }

    if (prefill) {
      prefill.addEventListener('change', function () {
        var clienteId = prefill.value;
        if (!clienteId) {
          if (boxSegmento) boxSegmento.hidden = true;
          if (boxTermos) boxTermos.hidden = true;
          if (chipsTermos) chipsTermos.innerHTML = '';
          if (selectSegmento) selectSegmento.innerHTML = '<option value="">— selecione um segmento —</option>';
          return;
        }

        fetchJSON('/mercado/api/cliente/' + encodeURIComponent(clienteId) + '/segmentos')
          .then(function (dados) {
            var segmentos = dados.segmentos || [];
            if (!selectSegmento || !boxSegmento) return;

            if (!segmentos.length) {
              boxSegmento.hidden = true;
              if (boxTermos) boxTermos.hidden = true;
              if (dados.fallback_termos) {
                var primeiro = dados.fallback_termos.split(',')[0].trim();
                $('#termo').value = primeiro || dados.fallback_termos;
              }
              return;
            }

            var ativos = segmentos.filter(function (s) { return s.ativo; });
            var inativos = segmentos.filter(function (s) { return !s.ativo; });
            var opcoes = [];

            ativos.forEach(function (s) {
              opcoes.push(
                '<option value="' + esc(s.id) + '" data-nome="' + esc(s.nome) + '" data-termos="' +
                esc(s.termos_combinados || '') + '">● ' + esc(s.nome) + ' (Monitorado)</option>'
              );
            });

            inativos.forEach(function (s) {
              opcoes.push(
                '<option value="' + esc(s.id) + '" data-nome="' + esc(s.nome) + '" data-termos="' +
                esc(s.termos_combinados || '') + '">○ ' + esc(s.nome) + ' (Inativo / Diagnóstico)</option>'
              );
            });

            selectSegmento.innerHTML = opcoes.join('');
            boxSegmento.hidden = false;
            aplicarSegmentoSelecionado();
          })
          .catch(function (erro) {
            console.error('Falha ao carregar segmentos do cliente:', erro);
            var opcao = prefill.options[prefill.selectedIndex];
            var fallback = (opcao && opcao.dataset && opcao.dataset.palavras) ? opcao.dataset.palavras : '';
            if (fallback) {
              $('#termo').value = fallback.split(',')[0].trim();
            }
          });
      });
    }

    var form = $('#form-mercado');
    if (form) {
      form.addEventListener('submit', function (evento) {
        evento.preventDefault();
        pesquisar();
      });
    }

    var selSegPadrao = $('#segmento-padrao');
    var boxSugSeg = $('#sugestoes-segmento-padrao');
    var chipsSugSeg = $('#chips-sugestoes-segmento');

    function normSimples(txt) {
      return String(txt || '').toLowerCase()
        .normalize('NFD').replace(/[\u0300-\u036f]/g, '').trim();
    }

    function obterSegmentoPadraoObj(id) {
      var lista = CFG.segmentosPadrao || [];
      for (var i = 0; i < lista.length; i++) {
        if (lista[i].id === id) return lista[i];
      }
      return null;
    }

    function atualizarSugestoesSegmento(textoDigitado) {
      if (!boxSugSeg || !chipsSugSeg) return;
      var norm = normSimples(textoDigitado);
      if (norm.length < 2) {
        boxSugSeg.hidden = true;
        chipsSugSeg.innerHTML = '';
        return;
      }
      var atualId = selSegPadrao ? selSegPadrao.value : '';
      var matches = [];
      (CFG.segmentosPadrao || []).forEach(function (seg) {
        if (seg.id === atualId) return;
        var pontos = 0;
        if (normSimples(seg.nome).indexOf(norm) !== -1) pontos += 3;
        (seg.gatilhos || []).forEach(function (g) {
          var gn = normSimples(g);
          if (gn && (norm.indexOf(gn) !== -1 || gn.indexOf(norm) !== -1)) pontos += 2;
        });
        if (pontos > 0) matches.push({ pontos: pontos, seg: seg });
      });
      matches.sort(function (a, b) { return b.pontos - a.pontos; });
      var top = matches.slice(0, 3);
      if (!top.length) {
        boxSugSeg.hidden = true;
        chipsSugSeg.innerHTML = '';
        return;
      }
      chipsSugSeg.innerHTML = top.map(function (m) {
        return '<button type="button" class="mk-chip" data-seg-id="' + esc(m.seg.id) + '">' +
          '<i class="fa-solid fa-layer-group"></i> ' + esc(m.seg.nome) + '</button>';
      }).join('');
      boxSugSeg.hidden = false;
      chipsSugSeg.querySelectorAll('[data-seg-id]').forEach(function (btn) {
        btn.addEventListener('click', function () {
          if (selSegPadrao) {
            selSegPadrao.value = btn.dataset.segId;
            selSegPadrao.dispatchEvent(new Event('change'));
          }
          boxSugSeg.hidden = true;
        });
      });
    }

    if (selSegPadrao) {
      selSegPadrao.addEventListener('change', function () {
        var seg = obterSegmentoPadraoObj(selSegPadrao.value);
        var campoTermo = $('#termo');
        if (seg) {
          if (campoTermo) {
            var termoAtual = (campoTermo.value || '').trim();
            if (!termoAtual || campoTermo.dataset.autopreenchido === '1') {
              campoTermo.value = (seg.termos_busca || [])[0] || '';
              campoTermo.dataset.autopreenchido = '1';
            }
          }
          if (boxSugSeg) boxSugSeg.hidden = true;
        }
      });
    }

    var termo = $('#termo');
    if (termo) {
      termo.addEventListener('input', function () {
        termo.dataset.autopreenchido = '0';
        atualizarSugestoesSegmento(termo.value);
      });
    }

    var btnCancelar = $('#btn-cancelar');
    if (btnCancelar) {
      btnCancelar.addEventListener('click', cancelarConsulta);
    }

    var btnSync = $('#btn-sincronizar');
    if (btnSync) {
      btnSync.addEventListener('click', sincronizarCatalogo);
    }

    var btnImprimir = $('#btn-imprimir');
    if (btnImprimir) {
      btnImprimir.addEventListener('click', function () {
        if (!estado.consultaId) {
          aviso('aviso', 'Faça uma pesquisa primeiro para gerar o dossiê.');
          return;
        }
        window.open('/mercado/imprimir/' + estado.consultaId, '_blank');
      });
    }

    var btnExportarConsolidado = $('#btn-exportar-consolidado');
    if (btnExportarConsolidado) {
      btnExportarConsolidado.addEventListener('click', function () {
        if (estado.consultaId) {
          window.location.href = '/mercado/api/exportar/' + estado.consultaId + '/consolidado?formato=xlsx';
        }
      });
    }

    var modalFechar = $('#modal-fechar');
    if (modalFechar) {
      modalFechar.addEventListener('click', fecharModal);
    }
    var modal = $('#modal-detalhe');
    if (modal) {
      modal.addEventListener('click', function (evento) {
        if (evento.target === modal) fecharModal();
      });
    }
    document.addEventListener('keydown', function (evento) {
      if (evento.key === 'Escape') fecharModal();
    });
  }

  /* -------------------------- catálogo / resolução ------------------------ */
  function sincronizarCatalogo() {
    var botao = $('#btn-sincronizar');
    if (botao) { botao.disabled = true; botao.innerHTML = '<i class="fa-solid fa-circle-notch fa-spin"></i> Sincronizando...'; }
    aviso('info', 'Baixando o catálogo oficial (PDM e serviços). Isso leva cerca de 15 segundos.');

    fetchJSON(CFG.rotas.sincronizar, { method: 'POST' }).then(function () {
      var intervalo = setInterval(function () {
        fetchJSON(CFG.rotas.statusCatalogo).then(function (dados) {
          if (dados.sincronizacao && dados.sincronizacao.mensagem) {
            aviso('info', esc(dados.sincronizacao.mensagem));
          }
          if (dados.sincronizacao && !dados.sincronizacao.em_andamento) {
            clearInterval(intervalo);
            if (botao) { botao.disabled = false; botao.innerHTML = '<i class="fa-solid fa-rotate"></i> Sincronizar catálogo'; }
            if (dados.pronto) {
              aviso('ok', 'Catálogo oficial atualizado: <strong>' + num(dados.contagens.pdms) +
                '</strong> padrões de material e <strong>' + num(dados.contagens.servicos) +
                '</strong> serviços prontos para pesquisa.');
              var alerta = $('#alerta-catalogo');
              if (alerta) alerta.hidden = true;
              CFG.catalogoPronto = true;
            } else {
              aviso('erro', esc((dados.sincronizacao && dados.sincronizacao.erro) || 'Falha na sincronização.'));
            }
          }
        }).catch(function () { });
      }, 1200);
    }).catch(function (erro) {
      if (botao) { botao.disabled = false; botao.innerHTML = '<i class="fa-solid fa-rotate"></i> Sincronizar catálogo'; }
      aviso('erro', 'Não foi possível iniciar a sincronização: ' + esc(erro.message));
    });
  }

  /* ------------------------------- pesquisa ------------------------------- */
  function pesquisar() {
    var termo = ($('#termo').value || '').trim();
    var selSegPadrao = $('#segmento-padrao');
    var segmentoPadraoId = selSegPadrao ? (selSegPadrao.value || '').trim() : '';
    if (termo.length < 2 && !segmentoPadraoId) {
      aviso('aviso', 'Digite ao menos 2 caracteres ou selecione um segmento padrão.');
      return;
    }

    var botao = $('#btn-pesquisar');
    botao.disabled = true;
    botao.innerHTML = '<i class="fa-solid fa-circle-notch fa-spin"></i> Iniciando...';
    limparAviso();

    if (estado.polling) { clearInterval(estado.polling); estado.polling = null; }

    var campoExtra = $('#termo-adicional');
    var payload = {
      termo: termo,
      segmento_padrao: segmentoPadraoId,
      ufs: ufsSelecionadas(),
      municipios: estado.municipios.map(function (m) { return m.nome; }),
      municipios_codigos: estado.municipios.map(function (m) { return m.codigo; }),
      modalidades: modalidadesSelecionadas(),
      termo_adicional: campoExtra ? (campoExtra.value || '').trim() : '',
      cliente_nome: (function () {
        var select = $('#cliente-prefill');
        if (!select || !select.value) return '';
        var opcao = select.options[select.selectedIndex];
        return (opcao && opcao.dataset && opcao.dataset.nome) ? opcao.dataset.nome : '';
      })(),
      segmento_nome: (function () {
        var box = $('#box-segmento-cliente');
        var sel = $('#cliente-segmento');
        if (!box || box.hidden || !sel || !sel.value) return '';
        var opcao = sel.options[sel.selectedIndex];
        return (opcao && opcao.dataset && opcao.dataset.nome) ? opcao.dataset.nome : '';
      })()
    };

    fetchJSON(CFG.rotas.pesquisar, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    }).then(function (dados) {
      estado.consultaId = dados.consulta_id;
      estado.termo = dados.termo;
      estado.codigos = dados.codigos || [];
      estado.periodos = dados.periodos || {};
      estado.blocosRenderizados = {};
      estado.dadosBlocos = {};
      estado.charts = {};
      estado.concluido = false;
      estado.tempoInicio = Date.now();

      $('#estado-vazio').hidden = true;
      $('#blocos-anuais').innerHTML = '';
      var secProg = $('#progresso');
      secProg.hidden = false;
      secProg.style.display = '';
      var btnCancInicio = $('#btn-cancelar');
      if (btnCancInicio) btnCancInicio.hidden = false;
      $('#painel-geral').hidden = true;
      $('#previsao').hidden = true;
      $('#oportunidades').hidden = true;
      $('#rastreabilidade').hidden = true;

      var painelCod = $('#codigos-preview');
      if (painelCod) painelCod.hidden = true;

      desenharProgressoInicial(dados.periodos);
      iniciarPolling();

      var badge = $('#cliente-relatorio');
      if (badge) {
        if (dados.cliente) {
          $('#cliente-relatorio-nome').textContent = dados.cliente + (dados.segmento ? ' · ' + dados.segmento : '');
          badge.hidden = false;
        } else {
          badge.hidden = true;
        }
      }
    }).catch(function (erro) {
      aviso('erro', 'Não foi possível iniciar a pesquisa: ' + esc(erro.message));
    }).then(function () {
      botao.disabled = false;
      botao.innerHTML = '<i class="fa-solid fa-magnifying-glass-chart"></i> PESQUISAR MERCADO';
    });
  }

  function desenharProgressoInicial(periodos) {
    var container = $('#blocos-progresso');
    var anos = Object.keys(periodos || {}).map(Number).sort(function (a, b) { return b - a; });
    container.innerHTML = anos.map(function (ano, indice) {
      return '<div class="mk-bloco-prog" data-ano-prog="' + ano + '" style="border-top-color:' + CORES_ANO[indice % CORES_ANO.length] + '">' +
        '<div class="mk-bloco-prog-topo"><span>' + ano + '</span>' +
        '<span class="' + classeStatus('aguardando') + '">Aguardando</span></div>' +
        '<div class="mk-bloco-prog-msg">Na fila de consulta…</div>' +
        '<div class="mk-barra"><div class="mk-barra-fill" style="width:0%"></div></div>' +
        '</div>';
    }).join('');
  }

  function iniciarPolling() {
    estado.polling = setInterval(consultarStatus, 1400);
    consultarStatus();
  }

  function consultarStatus() {
    if (!estado.consultaId) return;
    fetchJSON('/mercado/api/status/' + estado.consultaId).then(function (dados) {
      atualizarProgresso(dados);
      (dados.blocos || []).forEach(function (bloco) {
        var finalizado = bloco.status === 'concluido' || bloco.status === 'parcial' || bloco.status === 'erro';
        if (finalizado && !estado.blocosRenderizados[bloco.ano]) {
          estado.blocosRenderizados[bloco.ano] = true;
          carregarBloco(bloco.ano);
        }
        if (finalizado && estado.dadosBlocos[bloco.ano] &&
            estado.dadosBlocos[bloco.ano].status !== bloco.status) {
          carregarBloco(bloco.ano);
        }
      });

      var finalizado = ['concluida', 'parcial', 'erro', 'cancelada'].indexOf(dados.status) !== -1;
      if (finalizado && !estado.concluido) {
        estado.concluido = true;
        clearInterval(estado.polling);
        estado.polling = null;
        $('#progresso').hidden = false;
        var btnCancFim = $('#btn-cancelar');
        if (btnCancFim) btnCancFim.hidden = true;
        carregarAnalisesGerais(dados);
      }
    }).catch(function (erro) {
      console.warn('Falha temporária ao consultar status:', erro && erro.message ? erro.message : erro);
    });
  }

  function atualizarProgresso(dados) {
    var barra = $('#barra-geral');
    if (barra) barra.style.width = (dados.percentual || 0) + '%';
    var titulo = $('#progresso-titulo');
    var blocos = dados.blocos || [];
    var todosAnosConcluidos = blocos.length > 0 && blocos.every(function (b) {
      return ['concluido', 'parcial', 'erro', 'cancelado'].indexOf(b.status) !== -1;
    });
    if (titulo) {
      var mapa = {
        em_andamento: todosAnosConcluidos
          ? 'Anos concluídos — consultando o PCA…'
          : 'Consultando os anos (' + Object.keys(estado.periodos).length + ' período(s))…',
        concluida: 'Consulta concluída.',
        parcial: 'Consulta concluída com ressalvas.',
        erro: 'A consulta terminou com erro.',
        cancelada: 'Consulta cancelada.'
      };
      titulo.textContent = mapa[dados.status] || 'Processando…';
    }
    var detalhe = $('#progresso-detalhe');
    if (detalhe) {
      var msgPca = (dados.pca && dados.pca.mensagem) ? dados.pca.mensagem : '';
      if (!msgPca && todosAnosConcluidos && dados.status === 'em_andamento') {
        msgPca = 'Aguardando leitura do PCA...';
      }
      detalhe.textContent = msgPca ? ('PCA: ' + msgPca) : '';
    }
    var tempo = $('#progresso-tempo');
    if (tempo) tempo.textContent = dados.tempo ? dados.tempo + 's' : '';

    var container = $('#blocos-progresso');
    if (!container) return;
    blocos.forEach(function (bloco, indice) {
      var card = container.querySelector('[data-ano-prog="' + bloco.ano + '"]') || container.children[indice];
      if (!card) return;
      var atual = card.querySelector('.mk-status');
      atual.className = classeStatus(bloco.status);
      atual.textContent = statusRotulo(bloco.status);
      card.querySelector('.mk-bloco-prog-msg').textContent = bloco.mensagem || '';
      var fill = card.querySelector('.mk-barra-fill');
      if (fill) fill.style.width = Math.max(2, bloco.progresso || 0) + '%';
    });
  }

  function cancelarConsulta() {
    if (!estado.consultaId) return;
    fetchJSON('/mercado/api/cancelar/' + estado.consultaId, { method: 'POST' }).then(function () {
      aviso('aviso', 'Cancelamento solicitado. Os blocos já concluídos serão preservados.');
    }).catch(function (erro) {
      aviso('erro', esc(erro.message));
    });
  }

  /* -------------------------- histórico de pesquisas ---------------------- */
  function abrirConsultaAnterior(consultaId) {
    fetchJSON('/mercado/api/status/' + consultaId).then(function (dados) {
      if (!dados || !dados.blocos) throw new Error('Consulta não encontrada.');

      estado.consultaId = consultaId;
      estado.termo = dados.termo || '';
      estado.blocosRenderizados = {};
      estado.dadosBlocos = {};
      estado.charts = {};
      estado.periodos = {};
      estado.concluido = true;

      (dados.blocos || []).forEach(function (bloco) {
        estado.periodos[bloco.ano] = { inicio: bloco.inicio, fim: bloco.fim };
      });

      $('#estado-vazio').hidden = true;
      $('#blocos-anuais').innerHTML = '';
      $('#progresso').hidden = true;
      $('#painel-geral').hidden = true;
      $('#previsao').hidden = true;
      $('#oportunidades').hidden = true;
      $('#rastreabilidade').hidden = true;

      var termo = $('#termo');
      if (termo && dados.termo) termo.value = dados.termo;

      (dados.blocos || []).forEach(function (bloco) {
        if (['concluido', 'parcial', 'erro'].indexOf(bloco.status) !== -1) {
          estado.blocosRenderizados[bloco.ano] = true;
          carregarBloco(bloco.ano);
        }
      });
      carregarAnalisesGerais(dados);
      aviso('info', 'Relatório de <strong>' + esc(dados.termo || '') +
            '</strong> reaberto a partir dos dados já armazenados.');
      window.scrollTo({ top: 0, behavior: 'smooth' });
    }).catch(function (erro) {
      aviso('erro', 'Não foi possível abrir a pesquisa: ' + esc(erro.message));
    });
  }

  function ligarHistorico() {
    $$('.mk-historico-item').forEach(function (botao) {
      botao.addEventListener('click', function () {
        abrirConsultaAnterior(botao.dataset.consulta);
      });
    });
  }

  /* -------------------------------- blocos -------------------------------- */
  function carregarBloco(ano) {
    fetchJSON('/mercado/api/bloco/' + estado.consultaId + '/' + ano).then(function (dados) {
      estado.dadosBlocos[ano] = dados;
      if (!dados.indicadores) return;
      desenharBloco(dados);
      if (dados.status === 'parcial' || dados.status === 'erro') {
        var avisos = (dados.meta && dados.meta.avisos) || [];
        if (avisos.length) {
          aviso('aviso', '<strong>' + ano + ':</strong> ' + avisos.map(esc).join('<br>'));
        }
      }
    }).catch(function (erro) {
      console.error('Falha ao carregar bloco', ano, erro);
    });
  }

  function desenharBloco(dados) {
    var ano = dados.ano;
    var anos = Object.keys(estado.periodos).map(Number).sort(function (a, b) { return b - a; });
    var indice = anos.indexOf(ano);
    var cor = CORES_ANO[(indice < 0 ? 0 : indice) % CORES_ANO.length];
    var id = 'bloco-' + ano;

    var existente = document.getElementById(id);
    if (existente) existente.remove();

    var indicadores = dados.indicadores || {};
    var meta = dados.meta || {};
    var parcial = dados.parcial || dados.status === 'parcial';

    var html = '' +
      '<section class="mk-bloco" id="' + id + '" style="--mk-acento:' + cor + '">' +
      '  <div class="mk-bloco-cabecalho">' +
      '    <div>' +
      '      <h3><i class="fa-solid fa-calendar-check" style="color:' + cor + '"></i> ' + esc(dados.rotulo) +
      '        <span class="' + classeStatus(dados.status) + '">' + statusRotulo(dados.status) + '</span>' +
      '      </h3>' +
      '      <div class="mk-bloco-periodo">Período consultado: ' + esc(dados.descricao_periodo) + '</div>' +
      '    </div>' +
      '    <div class="mk-bloco-acoes">' +
      '      <button type="button" class="mk-btn mk-btn-mini mk-btn-claro" data-acao="csv" data-ano="' + ano + '">' +
      '        <i class="fa-solid fa-file-csv"></i> CSV</button>' +
      '      <button type="button" class="mk-btn mk-btn-mini mk-btn-claro" data-acao="xlsx" data-ano="' + ano + '">' +
      '        <i class="fa-solid fa-file-excel"></i> Excel</button>' +
      '      <button type="button" class="mk-btn mk-btn-mini mk-btn-claro" data-acao="repetir" data-ano="' + ano + '">' +
      '        <i class="fa-solid fa-rotate"></i> Repetir este ano</button>' +
      '    </div>' +
      '  </div>' +
      '  <div class="mk-bloco-corpo">' +
      (parcial ? '<div class="mk-alerta mk-alerta-aviso"><i class="fa-solid fa-triangle-exclamation"></i><div>' +
        '<strong>Consulta parcial:</strong> ' + esc(((meta.avisos || [])[0]) || 'nem todos os dados puderam ser lidos.') +
        ' Os números abaixo refletem apenas o que foi retornado.</div></div>' : '') +
      '    <div class="mk-kpis" id="kpis-' + ano + '">' + kpisBloco(indicadores, ano, cor) + '</div>' +
      '    <div class="mk-grid-2">' +
      '      <div class="mk-card"><h4><i class="fa-solid fa-chart-column"></i> Evolução mensal do valor contratado</h4>' +
      '        <div class="mk-canvas mk-canvas-alto"><canvas id="ch-mensal-' + ano + '"></canvas></div></div>' +
      '      <div class="mk-card"><h4><i class="fa-solid fa-chart-pie"></i> Distribuição por modalidade</h4>' +
      '        <div class="mk-canvas mk-canvas-alto"><canvas id="ch-modal-' + ano + '"></canvas></div></div>' +
      '      <div class="mk-card"><h4><i class="fa-solid fa-map-location-dot"></i> Distribuição por região</h4>' +
      '        <div class="mk-canvas"><canvas id="ch-regiao-' + ano + '"></canvas></div></div>' +
      '      <div class="mk-card"><h4><i class="fa-solid fa-flag"></i> Distribuição por estado (top 12)</h4>' +
      '        <div class="mk-canvas"><canvas id="ch-uf-' + ano + '"></canvas></div></div>' +
      '      <div class="mk-card"><h4><i class="fa-solid fa-ranking-star"></i> Ranking dos órgãos que mais compraram</h4>' +
      '        <div class="mk-canvas"><canvas id="ch-orgaos-' + ano + '"></canvas></div></div>' +
      '      <div class="mk-card"><h4><i class="fa-solid fa-boxes-stacked"></i> Produtos e serviços mais contratados</h4>' +
      '        <div class="mk-tabela-scroll"><table class="mk-tabela" id="tab-produtos-' + ano + '"></table></div></div>' +
      '    </div>' +
      '    <div class="mk-card">' +
      '      <div class="mk-card-titulo"><h4><i class="fa-solid fa-table-list"></i> Tabela detalhada das contratações</h4>' +
      '        <span class="mk-mini" id="tab-info-' + ano + '"></span></div>' +
      '      <div class="mk-filtros-tabela">' +
      '        <input type="text" placeholder="Buscar por órgão, item, fornecedor, município..." id="tab-q-' + ano + '">' +
      '        <select id="tab-uf-' + ano + '"><option value="">Todas as UFs</option></select>' +
      '        <select id="tab-mod-' + ano + '"><option value="">Todas as modalidades</option></select>' +
      '        <input type="text" placeholder="Município" id="tab-mun-' + ano + '">' +
      '        <input type="number" placeholder="Valor mín." id="tab-vmin-' + ano + '" step="0.01">' +
      '        <input type="number" placeholder="Valor máx." id="tab-vmax-' + ano + '" step="0.01">' +
      '        <select id="tab-desc-' + ano + '" title="Curadoria manual">' +
      '          <option value="ativos">Ativos</option>' +
      '          <option value="somente">Somente descartados</option>' +
      '          <option value="todos">Todos (ativos + descartados)</option>' +
      '        </select>' +
      '      </div>' +
      '      <div class="mk-tabela-scroll"><table class="mk-tabela" id="tab-dados-' + ano + '"></table></div>' +
      '      <div class="mk-paginacao" id="tab-pag-' + ano + '"></div>' +
      '    </div>' +
      '    <div class="mk-meta-linha">' + metaLinha(dados, indicadores) + '</div>' +
      '  </div>' +
      '</section>';

    $('#blocos-anuais').insertAdjacentHTML('beforeend', html);

    $$('#bloco-' + ano + ' [data-acao]').forEach(function (botao) {
      botao.addEventListener('click', function () {
        var acao = botao.dataset.acao;
        var anoAlvo = botao.dataset.ano;
        if (acao === 'csv' || acao === 'xlsx') {
          window.location.href = '/mercado/api/exportar/' + estado.consultaId + '/' + anoAlvo + '?formato=' + acao;
        } else if (acao === 'repetir') {
          repetirBloco(anoAlvo);
        }
      });
    });

    var filtros = { q: '', uf: '', modalidade: '', municipio: '', valor_min: '', valor_max: '', mostrar_descartados: 'ativos', pagina: 1, por_pagina: 25, ordenar: 'data', direcao: 'desc' };
    estado.tabelas[ano] = filtros;

    preencherFacetas(ano, dados.facetas || {});
    ligarFiltrosTabela(ano);
    carregarTabela(ano);
    desenharGraficosBloco(ano, dados);
    desenharTabelaProdutos(ano, dados.produtos || []);
  }

  function kpisBloco(indicadores) {
    var cartoes = [
      { titulo: 'Contratações encontradas', valor: num(indicadores.contratacoes), sub: 'processos distintos com item homologado', classe: '' },
      { titulo: 'Itens contratados', valor: num(indicadores.itens), sub: 'linhas de item homologadas no segmento', classe: '' },
      { titulo: 'Valor total homologado', valor: brl(indicadores.valor_total), sub: 'soma real dos itens do segmento', classe: 'mk-ouro' },
      { titulo: 'Unidades contratadas', valor: num(indicadores.quantidade_total, 0), sub: 'quantidade homologada item a item', classe: '' },
      { titulo: 'Ticket médio por contratação', valor: brl(indicadores.ticket_medio), sub: 'valor total ÷ contratações', classe: '' },
      { titulo: 'Órgãos compradores', valor: num(indicadores.orgaos), sub: 'CNPJ/órgão distintos', classe: '' },
      { titulo: 'Fornecedores vencedores', valor: num(indicadores.fornecedores), sub: 'CNPJ/fornecedor distintos', classe: '' },
      { titulo: 'Estados envolvidos', valor: num(indicadores.estados), sub: num(indicadores.municipios) + ' município(s)', classe: '' }
    ];
    return cartoes.map(function (cartao) {
      return '<div class="mk-kpi"><div class="mk-kpi-titulo">' + cartao.titulo + '</div>' +
        '<div class="mk-kpi-valor ' + cartao.classe + '">' + cartao.valor + '</div>' +
        '<div class="mk-kpi-sub">' + cartao.sub + '</div></div>';
    }).join('');
  }

  function metaLinha(dados, indicadores) {
    var meta = dados.meta || {};
    var fontes = meta.fontes || {};
    var partes = [
      '<span><strong>Consulta realizada em</strong> ' + esc(dados.concluido_em || '—') + '</span>',
      '<span><strong>Candidatos avaliados na base</strong> ' + num(dados.api_total) + '</span>',
      '<span><strong>Após deduplicação</strong> ' + num(meta.apos_deduplicacao) + '</span>',
      '<span><strong>Itens expurgados (fora do segmento)</strong> ' + num(meta.expurgados_item_a_item || 0) + '</span>',
      '<span><strong>Base Local PNCP</strong> ' + num(fontes.base_local_pncp || indicadores.itens || 0) + '</span>',
      '<span><strong>Com link PNCP</strong> ' + num(indicadores.com_link_pncp) + '</span>'
    ];
    return partes.join('');
  }

  function desenharGraficosBloco(ano, dados) {
    var serie = dados.serie_mensal || {};
    desenharGrafico('ch-mensal-' + ano, {
      type: 'bar',
      data: {
        labels: serie.rotulos || MESES,
        datasets: [{
          label: 'Valor contratado (R$)',
          data: serie.valores || [],
          backgroundColor: CORES_ANO[0],
          borderRadius: 4,
          maxBarThickness: 26
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              label: function (item) { return brl(item.raw || 0); }
            }
          }
        },
        scales: { y: eixoValor(false), x: eixoCategoria(false, false) }
      }
    });

    var modalidades = dados.modalidades || [];
    desenharGrafico('ch-modal-' + ano, {
      type: 'doughnut',
      data: {
        labels: modalidades.map(function (m) { return m.nome; }),
        datasets: [{
          data: modalidades.map(function (m) { return m.valor; }),
          backgroundColor: CORES_GRAFICO,
          borderColor: '#fff',
          borderWidth: 2
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: {
          legend: { position: 'bottom', labels: { boxWidth: 10, font: { size: 10 } } },
          tooltip: { callbacks: { label: function (item) { return item.label + ': ' + brl(item.raw); } } }
        }
      }
    });

    var regioes = dados.regioes || [];
    desenharGrafico('ch-regiao-' + ano, {
      type: 'bar',
      data: {
        labels: regioes.map(function (r) { return r.nome; }),
        datasets: [{ label: 'Valor', data: regioes.map(function (r) { return r.valor; }),
                   backgroundColor: '#C2A263', borderRadius: 4, maxBarThickness: 34 }]
      },
      options: {
        indexAxis: 'y', responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false },
          tooltip: { callbacks: { label: function (i) { return brl(i.raw || 0); } } } },
        scales: { x: eixoValor(false), y: eixoCategoria(false, false) }
      }
    });

    var estados = (dados.estados || []).slice(0, 12);
    desenharGrafico('ch-uf-' + ano, {
      type: 'bar',
      data: {
        labels: estados.map(function (e) { return e.nome; }),
        datasets: [{ label: 'Valor', data: estados.map(function (e) { return e.valor; }),
                   backgroundColor: '#2E6B55', borderRadius: 3, maxBarThickness: 18 }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false },
          tooltip: { callbacks: { label: function (i) { return brl(i.raw || 0); } } } },
        scales: { y: eixoValor(false), x: eixoCategoria(false, true) }
      }
    });

    var orgaos = (dados.orgaos || []).slice(0, 8);
    desenharGrafico('ch-orgaos-' + ano, {
      type: 'bar',
      data: {
        labels: orgaos.map(function (o) { return (o.nome || '').substr(0, 34); }),
        datasets: [{ label: 'Valor', data: orgaos.map(function (o) { return o.valor; }),
                   backgroundColor: '#0B2B22', borderRadius: 3, maxBarThickness: 18 }]
      },
      options: {
        indexAxis: 'y', responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false },
          tooltip: { callbacks: {
            label: function (i) { return brl(i.raw || 0); },
            title: function (itens) { return orgaos[itens[0].dataIndex].nome; }
          } } },
        scales: { x: eixoValor(false), y: eixoCategoria(false, false) }
      }
    });
  }

  function desenharTabelaProdutos(ano, produtos) {
    var tabela = document.getElementById('tab-produtos-' + ano);
    if (!tabela) return;
    var top = produtos.slice(0, 10);
    if (!top.length) {
      tabela.innerHTML = '<tbody><tr><td class="mk-mini">Sem dados de produto para o período.</td></tr></tbody>';
      return;
    }
    tabela.innerHTML = '<thead><tr><th>Produto / serviço</th><th class="num">Valor</th>' +
      '<th class="num">Part.</th><th class="num">Itens</th></tr></thead><tbody>' +
      top.map(function (produto) {
        return '<tr><td>' + esc((produto.nome || '').substr(0, 70)) + '</td>' +
          '<td class="num">' + brlCurto(produto.valor) + '</td>' +
          '<td class="num">' + pct(produto.participacao) + '</td>' +
          '<td class="num">' + num(produto.itens) + '</td></tr>';
      }).join('') + '</tbody>';
  }

  function preencherFacetas(ano, facetas) {
    var selectUf = document.getElementById('tab-uf-' + ano);
    var selectMod = document.getElementById('tab-mod-' + ano);
    if (selectUf) {
      selectUf.innerHTML = '<option value="">Todas as UFs</option>' +
        (facetas.ufs || []).map(function (uf) { return '<option value="' + esc(uf) + '">' + esc(uf) + '</option>'; }).join('');
    }
    if (selectMod) {
      selectMod.innerHTML = '<option value="">Todas as modalidades</option>' +
        (facetas.modalidades || []).map(function (m) {
          return '<option value="' + esc(m) + '">' + esc(m) + '</option>';
        }).join('');
    }
  }

  function ligarFiltrosTabela(ano) {
    var mapa = {
      'tab-q-': 'q', 'tab-uf-': 'uf', 'tab-mod-': 'modalidade', 'tab-mun-': 'municipio',
      'tab-vmin-': 'valor_min', 'tab-vmax-': 'valor_max', 'tab-desc-': 'mostrar_descartados'
    };
    Object.keys(mapa).forEach(function (prefixo) {
      var campo = document.getElementById(prefixo + ano);
      if (!campo) return;
      var evento = campo.tagName === 'SELECT' ? 'change' : 'input';
      var timeout = null;
      campo.addEventListener(evento, function () {
        clearTimeout(timeout);
        timeout = setTimeout(function () {
          estado.tabelas[ano][mapa[prefixo]] = campo.value;
          estado.tabelas[ano].pagina = 1;
          carregarTabela(ano);
        }, 380);
      });
    });
  }

  var COLUNAS_TABELA = [
    { chave: 'data', rotulo: 'Data', ordenavel: true, tipo: 'data' },
    { chave: 'orgao', rotulo: 'Órgão contratante', ordenavel: true },
    { chave: 'unidade', rotulo: 'Unidade compradora', ordenavel: true },
    { chave: 'uf', rotulo: 'UF', ordenavel: true },
    { chave: 'municipio', rotulo: 'Município', ordenavel: true },
    { chave: 'numero_contratacao', rotulo: 'Nº contratação', ordenavel: true },
    { chave: 'modalidade', rotulo: 'Modalidade', ordenavel: true },
    { chave: 'descricao_item', rotulo: 'Descrição do item', ordenavel: true },
    { chave: 'quantidade', rotulo: 'Qtd', ordenavel: true, tipo: 'num' },
    { chave: 'unidade_fornecimento', rotulo: 'Un.', ordenavel: true },
    { chave: 'valor_unitario', rotulo: 'Vlr unitário', ordenavel: true, tipo: 'moeda' },
    { chave: 'valor_total', rotulo: 'Valor total', ordenavel: true, tipo: 'moeda' },
    { chave: 'fornecedor', rotulo: 'Fornecedor vencedor', ordenavel: true },
    { chave: 'cnpj_fornecedor', rotulo: 'CNPJ', ordenavel: true },
    { chave: 'link', rotulo: 'Fonte', ordenavel: false, tipo: 'link' },
    { chave: '_curadoria', rotulo: 'Curadoria', ordenavel: false, tipo: 'curadoria' }
  ];

  function carregarTabela(ano) {
    var filtros = estado.tabelas[ano];
    var parametros = new URLSearchParams({
      q: filtros.q || '', uf: filtros.uf || '', modalidade: filtros.modalidade || '',
      municipio: filtros.municipio || '', valor_min: filtros.valor_min || '',
      valor_max: filtros.valor_max || '', mostrar_descartados: filtros.mostrar_descartados || 'ativos', pagina: filtros.pagina || 1,
      por_pagina: filtros.por_pagina || 25, ordenar: filtros.ordenar || 'data',
      direcao: filtros.direcao || 'desc'
    });

    fetchJSON('/mercado/api/tabela/' + estado.consultaId + '/' + ano + '?' + parametros.toString())
      .then(function (dados) {
        desenharTabela(ano, dados);
      }).catch(function (erro) {
        console.error('Falha na tabela', erro);
      });
  }

  function desenharTabela(ano, dados) {
    var tabela = document.getElementById('tab-dados-' + ano);
    if (!tabela) return;
    var filtros = estado.tabelas[ano];

    var cabecalho = '<thead><tr>' + COLUNAS_TABELA.map(function (coluna) {
      var seta = '';
      if (filtros.ordenar === coluna.chave) seta = filtros.direcao === 'asc' ? ' ▲' : ' ▼';
      return '<th class="' + (coluna.tipo === 'num' || coluna.tipo === 'moeda' ? 'num ' : '') +
        (coluna.ordenavel ? 'mk-ordenavel' : '') + '"' +
        (coluna.ordenavel ? ' data-ordenar="' + coluna.chave + '"' : '') + '>' +
        esc(coluna.rotulo) + seta + '</th>';
    }).join('') + '</tr></thead>';

    var corpo = (dados.registros || []).map(function (registro) {
      var ehDesc = Boolean(registro.descartado);
      return '<tr class="mk-linha-detalhe' + (ehDesc ? ' mk-tr-descartado' : '') + '" data-chave="' + esc(registro.chave) + '"' +
        ' data-ano="' + ano + '" title="Clique para ver os detalhes do registro">' +
        COLUNAS_TABELA.map(function (coluna) {
          var valor = registro[coluna.chave];
          if (coluna.tipo === 'data') return '<td>' + dataBR(valor) + '</td>';
          if (coluna.tipo === 'num') return '<td class="num">' + num(valor, 2) + '</td>';
          if (coluna.tipo === 'moeda') return '<td class="num">' + brl(valor) + '</td>';
          if (coluna.tipo === 'link') {
            return '<td>' + (valor
              ? '<a class="mk-link" href="' + esc(valor) + '" target="_blank" rel="noopener">PNCP</a>'
              : '<span class="mk-mini" title="Sem link direto de contratação PNCP">—</span>') + '</td>';
          }
          if (coluna.tipo === 'curadoria') {
            var descFlag = Boolean(registro.descartado);
            return '<td><button type="button" class="mk-btn-curadoria' + (descFlag ? ' restaurar' : '') + '"' +
              ' data-reg-id="' + esc(registro.id) + '" data-descartar="' + (descFlag ? '0' : '1') + '">' +
              (descFlag ? '<i class="fa-solid fa-rotate-left"></i> Restaurar' : '<i class="fa-solid fa-trash-can"></i> Descartar') +
              '</button></td>';
          }
          if (coluna.chave === 'descricao_item') {
            return '<td class="mk-descricao">' + esc((valor || '').substr(0, 150)) + '</td>';
          }
          return '<td>' + esc(valor || '—') + '</td>';
        }).join('') + '</tr>';
    }).join('');

    if (!corpo) {
      corpo = '<tr><td colspan="' + COLUNAS_TABELA.length + '" class="mk-mini">' +
        'Nenhum registro encontrado com os filtros aplicados.</td></tr>';
    }

    tabela.innerHTML = cabecalho + '<tbody>' + corpo + '</tbody>';

    tabela.querySelectorAll('[data-ordenar]').forEach(function (celula) {
      celula.addEventListener('click', function () {
        var coluna = celula.dataset.ordenar;
        var filtrosAtuais = estado.tabelas[ano];
        if (filtrosAtuais.ordenar === coluna) {
          filtrosAtuais.direcao = filtrosAtuais.direcao === 'asc' ? 'desc' : 'asc';
        } else {
          filtrosAtuais.ordenar = coluna;
          filtrosAtuais.direcao = 'asc';
        }
        filtrosAtuais.pagina = 1;
        carregarTabela(ano);
      });
    });

    tabela.querySelectorAll('.mk-linha-detalhe').forEach(function (linha) {
      linha.addEventListener('click', function (evento) {
        if (evento.target.closest('a') || evento.target.closest('.mk-btn-curadoria')) return;
        abrirDetalhe(ano, linha.dataset.chave);
      });
    });

    tabela.querySelectorAll('.mk-btn-curadoria').forEach(function (btn) {
      btn.addEventListener('click', function (evento) {
        evento.stopPropagation();
        var regId = parseInt(btn.dataset.regId, 10);
        var descartar = btn.dataset.descartar === '1';
        btn.disabled = true;
        fetchJSON('/mercado/api/registro/' + regId + '/descartar', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ descartado: descartar, motivo: descartar ? 'Curadoria manual' : null })
        }).then(function () {
          carregarBloco(ano);
          carregarConsolidado();
          carregarPrevisao();
          carregarOportunidades();
        }).catch(function (erro) {
          btn.disabled = false;
          aviso('erro', 'Falha na curadoria: ' + esc(erro.message));
        });
      });
    });

    var info = document.getElementById('tab-info-' + ano);
    if (info) {
      var badgeDesc = (dados.total_descartados > 0)
        ? ' <span class="mk-badge-descartados"><i class="fa-solid fa-filter-circle-xmark"></i> ' + num(dados.total_descartados) + ' descartado(s)</span>'
        : '';
      info.innerHTML = num(dados.total) + ' registro(s) · soma ' + brlCurto(dados.soma_valor) +
        ' · quantidade ' + num(dados.soma_quantidade, 2) + badgeDesc;
    }

    var paginacao = document.getElementById('tab-pag-' + ano);
    if (paginacao) {
      paginacao.innerHTML =
        '<div>Página ' + dados.pagina + ' de ' + dados.paginas + '</div>' +
        '<div class="mk-paginacao-botoes">' +
        '<select id="tab-pp-' + ano + '">' +
        [10, 25, 50, 100].map(function (valor) {
          return '<option value="' + valor + '"' + (estado.tabelas[ano].por_pagina === valor ? ' selected' : '') +
            '>' + valor + ' por página</option>';
        }).join('') + '</select>' +
        '<button type="button" class="mk-btn mk-btn-mini mk-btn-claro" data-pagina="' + (dados.pagina - 1) + '"' +
        (dados.pagina <= 1 ? ' disabled' : '') + '>Anterior</button>' +
        '<button type="button" class="mk-btn mk-btn-mini mk-btn-claro" data-pagina="' + (dados.pagina + 1) + '"' +
        (dados.pagina >= dados.paginas ? ' disabled' : '') + '>Próxima</button>' +
        '</div>';

      paginacao.querySelectorAll('[data-pagina]').forEach(function (botao) {
        botao.addEventListener('click', function () {
          estado.tabelas[ano].pagina = parseInt(botao.dataset.pagina, 10);
          carregarTabela(ano);
        });
      });
      var seletor = document.getElementById('tab-pp-' + ano);
      if (seletor) {
        seletor.addEventListener('change', function () {
          estado.tabelas[ano].por_pagina = parseInt(seletor.value, 10);
          estado.tabelas[ano].pagina = 1;
          carregarTabela(ano);
        });
      }
    }
  }

  function repetirBloco(ano) {
    fetchJSON('/mercado/api/repetir/' + estado.consultaId + '/' + ano, { method: 'POST' })
      .then(function () {
        estado.blocosRenderizados[ano] = false;
        delete estado.dadosBlocos[ano];
        var bloco = document.getElementById('bloco-' + ano);
        if (bloco) bloco.remove();
        aviso('info', 'Repetindo a consulta do ano ' + ano + '. Os demais blocos foram preservados.');
        if (!estado.polling) {
          estado.concluido = false;
          iniciarPolling();
        }
      }).catch(function (erro) {
        aviso('erro', 'Não foi possível repetir o bloco: ' + esc(erro.message));
      });
  }

  /* ---------------------------- painel geral ------------------------------ */
  function carregarAnalisesGerais(statusFinal) {
    carregarConsolidado();
    carregarPrevisao();
    carregarOportunidades();
    carregarPca();
    carregarRastreabilidade();
    if (statusFinal && statusFinal.status === 'cancelada') {
      aviso('aviso', 'A consulta foi cancelada. Os blocos concluídos continuam disponíveis.');
    }
  }

  function carregarConsolidado() {
    fetchJSON('/mercado/api/consolidado/' + estado.consultaId).then(function (dados) {
      desenharConsolidado(dados);
    }).catch(function (erro) {
      console.error('Falha no consolidado', erro);
    });
  }

  function desenharConsolidado(dados) {
    var secao = $('#painel-geral');
    secao.hidden = false;
    var ind = dados.indicadores || {};

    var kpis = [
      { titulo: 'Valor total no período', valor: brl(ind.valor_total), classe: 'mk-ouro' },
      { titulo: 'Contratações', valor: num(ind.contratacoes) },
      { titulo: 'Itens contratados', valor: num(ind.itens) },
      { titulo: 'Órgãos compradores', valor: num(ind.orgaos) },
      { titulo: 'Fornecedores', valor: num(ind.fornecedores) },
      { titulo: 'Estados atendidos', valor: num(ind.estados) },
      { titulo: 'Ticket médio', valor: brl(ind.ticket_medio) }
    ];
    $('#dark-kpis').innerHTML = kpis.map(function (kpi) {
      return '<div class="mk-dark-kpi"><div class="mk-kpi-titulo">' + kpi.titulo + '</div>' +
        '<div class="mk-kpi-valor ' + (kpi.classe || '') + '">' + kpi.valor + '</div></div>';
    }).join('');

    var serie = dados.serie_anual || [];
    desenharGrafico('grafico-evolucao-valor', {
      type: 'line',
      data: {
        labels: serie.map(function (s) { return s.ano; }),
        datasets: [{
          label: 'Valor contratado',
          data: serie.map(function (s) { return s.valor; }),
          borderColor: '#C2A263',
          backgroundColor: 'rgba(194,162,99,0.22)',
          fill: true, tension: 0.3, pointRadius: 4, pointBackgroundColor: '#C2A263'
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false },
          tooltip: { callbacks: { label: function (i) { return brl(i.raw || 0); } } } },
        scales: {
          y: { beginAtZero: true, grid: { color: 'rgba(255,255,255,0.08)' },
            ticks: { color: '#9FB3C8', callback: function (v) { return brlCurto(v); } } },
          x: { grid: { display: false }, ticks: { color: '#9FB3C8' } }
        }
      }
    });

    desenharGrafico('grafico-evolucao-qtd', {
      type: 'bar',
      data: {
        labels: serie.map(function (s) { return s.ano; }),
        datasets: [{ label: 'Quantidade', data: serie.map(function (s) { return s.quantidade; }),
                   backgroundColor: '#E5CFA0', borderRadius: 4, maxBarThickness: 40 }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false },
          tooltip: { callbacks: { label: function (i) { return num(i.raw, 0); } } } },
        scales: {
          y: { beginAtZero: true, grid: { color: 'rgba(255,255,255,0.08)' },
            ticks: { color: '#9FB3C8' } },
          x: { grid: { display: false }, ticks: { color: '#9FB3C8' } }
        }
      }
    });

    var estados = (dados.estados || []).slice(0, 10);
    desenharGrafico('grafico-dark-uf', {
      type: 'bar',
      data: {
        labels: estados.map(function (e) { return e.nome; }),
        datasets: [{ label: 'Valor', data: estados.map(function (e) { return e.valor; }),
                   backgroundColor: '#2E6B55', borderRadius: 3, maxBarThickness: 16 }]
      },
      options: {
        indexAxis: 'y', responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false },
          tooltip: { callbacks: { label: function (i) { return brl(i.raw || 0); } } } },
        scales: {
          x: { beginAtZero: true, grid: { color: 'rgba(255,255,255,0.08)' },
            ticks: { color: '#9FB3C8', callback: function (v) { return brlCurto(v); } } },
          y: { grid: { display: false }, ticks: { color: '#9FB3C8', font: { size: 10 } } }
        }
      }
    });

    var modalidades = dados.modalidades || [];
    desenharGrafico('grafico-dark-modal', {
      type: 'doughnut',
      data: {
        labels: modalidades.map(function (m) { return m.nome; }),
        datasets: [{ data: modalidades.map(function (m) { return m.valor; }),
                   backgroundColor: ['#C2A263', '#2E6B55', '#E5CFA0', '#46806A', '#9A7B2E', '#1F4D3D', '#D9C79A'],
                   borderColor: '#0A1B2B', borderWidth: 2 }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: {
          legend: { position: 'bottom', labels: { color: '#D6E2EC', boxWidth: 10, font: { size: 10 } } },
          tooltip: { callbacks: { label: function (i) { return i.label + ': ' + brl(i.raw); } } }
        }
      }
    });

    var comparativo = dados.comparativo || [];
    $('#tabela-comparativo').innerHTML =
      '<thead><tr><th>Ano</th><th class="num">Valor</th><th class="num">Itens</th>' +
      '<th class="num">Contratações</th><th class="num">Ticket médio</th>' +
      '<th class="num">Órgãos</th><th class="num">Fornecedores</th><th class="num">Variação</th></tr></thead><tbody>' +
      comparativo.map(function (linha, indice) {
        var variacao = indice === 0 ? '—' : null;
        if (variacao === null) {
          var anterior = comparativo[indice - 1];
          variacao = anterior && anterior.valor > 0
            ? pct((linha.valor / anterior.valor - 1) * 100) : '—';
        }
        return '<tr><td>' + linha.ano + (linha.ano_em_curso ? ' <span class="mk-tag">em curso</span>' : '') + '</td>' +
          '<td class="num">' + brl(linha.valor) + '</td>' +
          '<td class="num">' + num(linha.itens) + '</td>' +
          '<td class="num">' + num(linha.contratacoes) + '</td>' +
          '<td class="num">' + brl(linha.ticket_medio) + '</td>' +
          '<td class="num">' + num(linha.orgaos) + '</td>' +
          '<td class="num">' + num(linha.fornecedores) + '</td>' +
          '<td class="num">' + variacao + '</td></tr>';
      }).join('') + '</tbody>';

    $('#tabela-dark-orgaos').innerHTML =
      '<thead><tr><th>Órgão</th><th class="num">Valor</th><th class="num">Part.</th><th class="num">Itens</th></tr></thead><tbody>' +
      (dados.orgaos || []).map(function (orgao) {
        return '<tr><td>' + esc((orgao.nome || '').substr(0, 60)) + '</td>' +
          '<td class="num">' + brlCurto(orgao.valor) + '</td>' +
          '<td class="num">' + pct(orgao.participacao) + '</td>' +
          '<td class="num">' + num(orgao.itens) + '</td></tr>';
      }).join('') + '</tbody>';

    $('#tabela-dark-produtos').innerHTML =
      '<thead><tr><th>Produto / serviço</th><th class="num">Valor</th><th class="num">Part.</th><th class="num">Itens</th></tr></thead><tbody>' +
      (dados.produtos || []).map(function (produto) {
        return '<tr><td>' + esc((produto.nome || '').substr(0, 60)) + '</td>' +
          '<td class="num">' + brlCurto(produto.valor) + '</td>' +
          '<td class="num">' + pct(produto.participacao) + '</td>' +
          '<td class="num">' + num(produto.itens) + '</td></tr>';
      }).join('') + '</tbody>';

    var direcao = dados.direcao || {};
    var sazonalidade = dados.sazonalidade || {};
    $('#dark-rodape').innerHTML =
      '<div><strong>Tendência do segmento:</strong> ' + esc(direcao.descricao || '—') + '</div>' +
      '<div><strong>Meses de maior concentração:</strong> ' +
      esc((sazonalidade.meses_fortes || []).join(' · ') || '—') + '</div>' +
      '<div><strong>Deduplicação:</strong> ' + num(ind.registros_duplicados_removidos) +
      ' registro(s) repetido(s) removido(s) entre anos e fontes.</div>' +
      '<div><strong>Fonte:</strong> ' + esc(dados.fonte || 'Base local PNCP (itens homologados)') + '</div>';
  }

  /* ------------------------------- previsão ------------------------------- */
  function carregarPrevisao() {
    fetchJSON('/mercado/api/previsao/' + estado.consultaId).then(function (dados) {
      desenharPrevisao(dados);
    }).catch(function (erro) {
      console.error('Falha na previsão', erro);
    });
  }

  function desenharPrevisao(dados) {
    var secao = $('#previsao');
    secao.hidden = false;
    $('#previsao-atualizado').textContent = 'Referência: ' + dataBR(dados.data_referencia) +
      ' · ' + dados.meses_decorridos + ' mês(es) decorrido(s)';

    var confianca = dados.confianca || {};
    $('#previsao-confianca').innerHTML = 'Confiança: <strong>' + esc(confianca.rotulo || '—') +
      '</strong> (' + (confianca.pontos || 0) + '/100) · ' + esc(confianca.justificativa || '');

    var kpis = [
      { titulo: 'Já contratado em ' + dados.ano, valor: brl(dados.valor_contratado), classe: '' },
      { titulo: 'Estimativa até 31/12/' + dados.ano, valor: brl(dados.estimativa_fechamento), classe: 'mk-ouro' },
      { titulo: 'Adicional potencial', valor: brl(dados.valor_adicional_potencial), classe: '' },
      { titulo: 'Itens já contratados', valor: num(dados.itens_contratados), classe: '' }
    ];
    $('#previsao-kpis').innerHTML = kpis.map(function (kpi) {
      return '<div class="mk-kpi"><div class="mk-kpi-titulo">' + kpi.titulo + '</div>' +
        '<div class="mk-kpi-valor ' + (kpi.classe || '') + '">' + kpi.valor + '</div></div>';
    }).join('');

    $('#previsao-cenarios').innerHTML = (dados.cenarios || []).map(function (cenario) {
      var cor = cenario.cenario === 'Conservador' ? '#94A3B8'
        : (cenario.cenario === 'Otimista' ? '#2E6B55' : '#0B2B22');
      return '<div class="mk-cenario" style="border-left-color:' + cor + '">' +
        '<div class="mk-cenario-topo"><span class="mk-cenario-nome">' + esc(cenario.cenario) + '</span>' +
        '<span class="mk-cenario-valor">' + brl(cenario.valor_estimado) + '</span></div>' +
        '<div class="mk-mini">Adicional estimado: ' + brl(cenario.valor_adicional) +
        (cenario.quantidade_estimada ? ' · quantidade ~' + num(cenario.quantidade_estimada, 0) : '') + '</div>' +
        '<ul>' + (cenario.premissas || []).map(function (premissa) {
          return '<li>' + esc(premissa) + '</li>';
        }).join('') + '</ul></div>';
    }).join('');

    var mensal = dados.previsao_mensal || [];
    desenharGrafico('grafico-previsao-mensal', {
      type: 'bar',
      data: {
        labels: mensal.map(function (m) { return m.mes; }),
        datasets: [{ label: 'Valor previsto', data: mensal.map(function (m) { return m.valor_previsto; }),
                   backgroundColor: '#C2A263', borderRadius: 4, maxBarThickness: 34 }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false },
          tooltip: { callbacks: { label: function (i) { return brl(i.raw || 0); } } } },
        scales: { y: eixoValor(false), x: eixoCategoria(false, false) }
      }
    });

    var projecoes = dados.projecoes || {};
    $('#tabela-previsao-uf').innerHTML =
      '<thead><tr><th>UF</th><th class="num">Realizado</th><th class="num">Projetado</th><th class="num">Part.</th></tr></thead><tbody>' +
      (projecoes.estados || []).map(function (linha) {
        return '<tr><td>' + esc(linha.nome) + '</td><td class="num">' + brlCurto(linha.valor_realizado) +
          '</td><td class="num">' + brlCurto(linha.valor_projetado) +
          '</td><td class="num">' + pct(linha.participacao) + '</td></tr>';
      }).join('') + '</tbody>';

    $('#tabela-previsao-modal').innerHTML =
      '<thead><tr><th>Modalidade</th><th class="num">Realizado</th><th class="num">Projetado</th><th class="num">Part.</th></tr></thead><tbody>' +
      (projecoes.modalidades || []).map(function (linha) {
        return '<tr><td>' + esc(linha.nome) + '</td><td class="num">' + brlCurto(linha.valor_realizado) +
          '</td><td class="num">' + brlCurto(linha.valor_projetado) +
          '</td><td class="num">' + pct(linha.participacao) + '</td></tr>';
      }).join('') + '</tbody>';

    var base = dados.base_estatistica || {};
    $('#previsao-metodologia').innerHTML =
      '<div><strong>Metodologia:</strong> ' + esc(dados.metodologia || '') + '</div>' +
      '<div style="margin-top:6px"><strong>Base estatística:</strong> ' +
      'share médio de período ' + pct((base.share_medio || 0) * 100) +
      ' (quartis ' + pct((base.share_p25 || 0) * 100) + ' – ' + pct((base.share_p75 || 0) * 100) + ')' +
      ' · crescimento aplicado ' + pct((base.crescimento_aplicado || 0) * 100) +
      ' · anos completos: ' + esc((base.anos_completos || []).join(', ') || 'nenhum') + '</div>' +
      ((dados.limitacao) ? '<div style="margin-top:6px;color:#9A3412"><strong>Limitação:</strong> ' +
        esc(dados.limitacao) + '</div>' : '') +
      ((dados.avisos || []).length ? '<div style="margin-top:6px"><strong>Avisos:</strong> ' +
        esc(dados.avisos.join(' ')) + '</div>' : '') +
      '<div style="margin-top:6px"><strong>Importante:</strong> ' + esc(dados.disclaimer || '') + '</div>';

    desenharPcaInline(dados);
  }

  function desenharPcaInline(dados) {
    var pca = dados.pca || {};
    var proximo = dados.proximo_ano || {};
    var cruzamento = dados.cruzamento_pca || [];
    var link = $('#pca-link');
    if (link) link.href = 'https://pncp.gov.br/app/pca';

    var html = '';
    if (!proximo.tem_pca) {
      var detalhePca = (dados.pca_status && dados.pca_status.mensagem)
        ? '<div class="mk-mini" style="margin-top:6px">' + esc(dados.pca_status.mensagem) + '</div>' : '';
      html += '<div class="mk-alerta mk-alerta-aviso"><i class="fa-solid fa-triangle-exclamation"></i><div>' +
        '<strong>PCA ' + (proximo.ano_alvo || '') + ' não localizado para este segmento.</strong> ' +
        esc(proximo.observacao || '') + detalhePca +
        '</div></div>';
    } else {
      html += '<div class="mk-kpis mk-kpis-4">' +
        '<div class="mk-kpi"><div class="mk-kpi-titulo">Planejado no PCA ' + proximo.ano_alvo + '</div>' +
        '<div class="mk-kpi-valor mk-ouro">' + brl(proximo.valor_planejado_pca) + '</div>' +
        '<div class="mk-kpi-sub">soma dos itens de planejamento oficiais</div></div>' +
        '<div class="mk-kpi"><div class="mk-kpi-titulo">Itens planejados</div>' +
        '<div class="mk-kpi-valor">' + num(proximo.itens_planejados_pca) + '</div></div>' +
        '<div class="mk-kpi"><div class="mk-kpi-titulo">Média histórica contratada</div>' +
        '<div class="mk-kpi-valor">' + brl(proximo.base_historica_media) + '</div>' +
        '<div class="mk-kpi-sub">média dos anos completos consultados</div></div>' +
        '<div class="mk-kpi"><div class="mk-kpi-titulo">Órgãos com plano</div>' +
        '<div class="mk-kpi-valor">' + num(pca.orgaos) + '</div></div>' +
        '</div>' +
        (proximo.cobertura_pca_pct !== null && proximo.cobertura_pca_pct !== undefined
          ? '<div class="mk-mini" style="margin-top:10px">Cobertura do plano localizado: <strong>' +
            pct(proximo.cobertura_pca_pct) + '</strong> da tendência histórica do segmento' +
            (proximo.pca_parcial
              ? ' — <span style="color:#9A3412">plano parcial: usado como piso da projeção, ' +
                'pois parte dos órgãos ainda não publicou o PCA.</span>'
              : ' — o plano é usado como teto oficial.') +
            '</div>'
          : '');
    }

    if ((proximo.cenarios || []).length || cruzamento.length) {
      html += '<div class="mk-grid-2" style="margin-top:14px">' +
        '<div class="mk-card-interno"><h5>Cenários para ' + (proximo.ano_alvo || '') + '</h5>' +
        '<div class="mk-cenarios">' + (proximo.cenarios || []).map(function (cenario) {
          var cor = cenario.cenario === 'Conservador' ? '#94A3B8'
            : (cenario.cenario === 'Otimista' ? '#2E6B55' : '#0B2B22');
          return '<div class="mk-cenario" style="border-left-color:' + cor + '">' +
            '<div class="mk-cenario-topo"><span class="mk-cenario-nome">' + esc(cenario.cenario) + '</span>' +
            '<span class="mk-cenario-valor">' + brl(cenario.valor_estimado) + '</span></div></div>';
        }).join('') + '</div>' +
        '<div class="mk-mini" style="margin-top:8px">' + esc(proximo.observacao || '') + '</div></div>' +
        '<div class="mk-card-interno"><h5>Planejado × realizado no ano vigente (por órgão)</h5>' +
        '<div class="mk-tabela-scroll"><table class="mk-tabela" id="tabela-pca-cruzamento"></table></div></div>' +
        '</div>';
    }

    $('#pca-conteudo').innerHTML = html;

    var tabela = document.getElementById('tabela-pca-cruzamento');
    if (tabela) {
      if (!cruzamento.length) {
        tabela.innerHTML = '<tbody><tr><td class="mk-mini">Sem itens de PCA para comparar.</td></tr></tbody>';
      } else {
        tabela.innerHTML = '<thead><tr><th>Órgão</th><th class="num">Planejado</th>' +
          '<th class="num">Contratado</th><th class="num">Saldo</th><th class="num">Execução</th></tr></thead><tbody>' +
          cruzamento.map(function (linha) {
            return '<tr><td>' + esc((linha.orgao || '').substr(0, 55)) + '</td>' +
              '<td class="num">' + brlCurto(linha.planejado) + '</td>' +
              '<td class="num">' + brlCurto(linha.contratado) + '</td>' +
              '<td class="num">' + brlCurto(linha.saldo) + '</td>' +
              '<td class="num">' + (linha.execucao_pct === null ? '—' : pct(linha.execucao_pct)) + '</td></tr>';
          }).join('') + '</tbody>';
      }
    }
  }

  function carregarPca() {
    /* O PCA já é exibido dentro da seção de previsão; nada extra aqui. */
  }

  /* ----------------------------- oportunidades ---------------------------- */
  function carregarOportunidades() {
    fetchJSON('/mercado/api/oportunidades/' + estado.consultaId).then(function (dados) {
      desenharOportunidades(dados);
    }).catch(function (erro) {
      console.error('Falha em oportunidades', erro);
    });
  }

  function desenharOportunidades(dados) {
    var secao = $('#oportunidades');
    secao.hidden = false;

    var criterios = dados.criterios || {};
    $('#oportunidades-criterios').textContent = criterios.descricao || '';

    $('#tabela-oportunidades').innerHTML =
      '<thead><tr><th>Órgão</th><th class="num">Pontuação</th><th class="num">Valor histórico</th>' +
      '<th class="num">Contratações</th><th class="num">Anos</th><th>Situação</th><th>Última compra</th></tr></thead><tbody>' +
      (dados.ranking || []).map(function (linha) {
        return '<tr><td>' + esc(linha.orgao) + '</td>' +
          '<td class="num"><strong>' + num(linha.pontuacao, 1) + '</strong></td>' +
          '<td class="num">' + brlCurto(linha.valor_total) + '</td>' +
          '<td class="num">' + num(linha.contratacoes) + '</td>' +
          '<td class="num">' + num((linha.anos_com_compra || []).length) + '</td>' +
          '<td>' + (linha.comprou_no_ano_vigente
            ? '<span class="mk-tag">Comprador ativo</span>'
            : '<span class="mk-tag" style="background:#FEF2F2;border-color:#FCA5A5;color:#991B1B">Oportunidade</span>') + '</td>' +
          '<td>' + dataBR(linha.ultima_compra) + '</td></tr>';
      }).join('') + '</tbody>';

    $('#tabela-inativos').innerHTML =
      '<thead><tr><th>Órgão</th><th class="num">Valor histórico</th><th class="num">Contratações</th><th>Última compra</th></tr></thead><tbody>' +
      ((dados.orgaos_inativos_no_ano || []).map(function (linha) {
        return '<tr><td>' + esc(linha.orgao) + '</td><td class="num">' + brlCurto(linha.valor_total) +
          '</td><td class="num">' + num(linha.contratacoes) + '</td>' +
          '<td>' + dataBR(linha.ultima_compra) + '</td></tr>';
      }).join('') || '<tr><td colspan="4" class="mk-mini">Nenhum órgão nesta condição.</td></tr>') + '</tbody>';

    $('#tabela-estados').innerHTML =
      '<thead><tr><th>Estado</th><th class="num">Valor</th><th class="num">Órgãos</th><th class="num">Itens</th></tr></thead><tbody>' +
      (dados.estados || []).map(function (linha) {
        return '<tr><td>' + esc(linha.nome) + '</td><td class="num">' + brlCurto(linha.valor) +
          '</td><td class="num">' + num(linha.orgaos) + '</td><td class="num">' + num(linha.itens) + '</td></tr>';
      }).join('') + '</tbody>';

    $('#tabela-fornecedores').innerHTML =
      '<thead><tr><th>Fornecedor</th><th class="num">Valor</th><th class="num">Órgãos</th><th class="num">Anos</th></tr></thead><tbody>' +
      (dados.fornecedores || []).map(function (linha) {
        return '<tr><td>' + esc((linha.nome || '').substr(0, 55)) + '</td>' +
          '<td class="num">' + brlCurto(linha.valor) + '</td>' +
          '<td class="num">' + num(linha.orgaos) + '</td><td class="num">' + num(linha.anos) + '</td></tr>';
      }).join('') + '</tbody>';

    $('#tabela-crescimento').innerHTML =
      '<thead><tr><th>Produto / serviço</th><th class="num">1º ano</th><th class="num">Último ano</th><th class="num">Variação</th></tr></thead><tbody>' +
      ((dados.produtos_crescimento || []).map(function (linha) {
        var cor = linha.variacao_pct >= 0 ? '#166534' : '#991B1B';
        return '<tr><td>' + esc((linha.nome || '').substr(0, 55)) + '</td>' +
          '<td class="num">' + brlCurto(linha.valor_primeiro_ano) + '</td>' +
          '<td class="num">' + brlCurto(linha.valor_ultimo_ano) + '</td>' +
          '<td class="num" style="color:' + cor + '"><strong>' + pct(linha.variacao_pct) + '</strong></td></tr>';
      }).join('') || '<tr><td colspan="4" class="mk-mini">Base insuficiente para comparar anos.</td></tr>') + '</tbody>';

    var meses = dados.meses || {};
    desenharGrafico('grafico-meses-concentracao', {
      type: 'bar',
      data: {
        labels: meses.rotulos || MESES,
        datasets: [{ label: 'Valor contratado', data: meses.valores || [],
                   backgroundColor: '#0B2B22', borderRadius: 3, maxBarThickness: 30 }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false },
          tooltip: { callbacks: { label: function (i) { return brl(i.raw || 0); } } } },
        scales: { y: eixoValor(false), x: eixoCategoria(false, false) }
      }
    });

    $('#meses-destaque').innerHTML = 'Meses de maior concentração: <strong>' +
      esc((meses.top_meses || []).map(function (m) { return m.mes + ' (' + pct(m.participacao_pct) + ')'; }).join(' · ')) +
      '</strong>';

    $('#tabela-faixas').innerHTML =
      '<thead><tr><th>Faixa de valor do item</th><th class="num">Itens</th><th class="num">Valor</th></tr></thead><tbody>' +
      (dados.faixas || []).map(function (linha) {
        return '<tr><td>' + esc(linha.faixa) + '</td><td class="num">' + num(linha.itens) +
          '</td><td class="num">' + brlCurto(linha.valor) + '</td></tr>';
      }).join('') + '</tbody>';

    $('#oportunidades-disclaimer').textContent = dados.disclaimer || '';
  }

  /* --------------------------- rastreabilidade ---------------------------- */
  function carregarRastreabilidade() {
    fetchJSON('/mercado/api/log/' + estado.consultaId).then(function (dados) {
      var secao = $('#rastreabilidade');
      secao.hidden = false;
      var consulta = dados.consulta || {};
      var fontes = dados.fontes || [];

      var itens = [
        { titulo: 'Pesquisa', valor: consulta.termo || '' },
        { titulo: 'Consulta', valor: estado.consultaId },
        { titulo: 'Iniciada em', valor: consulta.criado_em || '—' },
        { titulo: 'Situação', valor: consulta.status || '—' },
        { titulo: 'Fonte de dados', valor: 'Base local PNCP (itens e resultados homologados) + PCA' },
        { titulo: 'Catálogo', valor: (CFG.catalogoPronto ? 'sincronizado' : 'pendente') }
      ];
      var html = itens.map(function (item) {
        return '<div class="mk-rastre-item"><strong>' + esc(item.titulo) + '</strong>' + esc(item.valor) + '</div>';
      }).join('');

      html += '<div class="mk-rastre-item" style="grid-column:1/-1"><strong>Registros por ano e fonte</strong>' +
        (fontes.length ? fontes.map(function (fonte) {
          return esc(fonte.ano) + ' · ' + esc(fonte.fonte) + ' · ' + num(fonte.itens) +
            ' registro(s) · ' + brlCurto(fonte.valor || 0);
        }).join('<br>') : 'Nenhum registro gravado.') + '</div>';

      html += '<div class="mk-rastre-item" style="grid-column:1/-1"><strong>Log de execução</strong>' +
        (dados.log || []).slice(0, 12).map(function (linha) {
          return '[' + esc(linha.criado_em) + '] ' + esc(linha.mensagem);
        }).join('<br>') + '</div>';

      $('#rastreabilidade-conteudo').innerHTML = html;
    }).catch(function () { });
  }

  /* -------------------------------- modal --------------------------------- */
  function abrirDetalhe(ano, chave) {
    fetchJSON('/mercado/api/detalhe/' + estado.consultaId + '/' + ano + '?chave=' + encodeURIComponent(chave))
      .then(function (registro) {
        var campos = [
          ['Data do resultado', dataBR(registro.data)],
          ['Órgão contratante', registro.orgao],
          ['Unidade compradora', registro.unidade],
          ['UF', registro.uf],
          ['Município', registro.municipio],
          ['Nº da contratação', registro.numero_contratacao],
          ['Nº de controle PNCP', registro.numero_controle_pncp],
          ['Modalidade', registro.modalidade],
          ['Forma / poder / esfera', [registro.forma, registro.poder, registro.esfera]
            .filter(Boolean).join(' · ')],
          ['Item', registro.descricao_item],
          ['Descrição detalhada', registro.descricao_detalhada],
          ['Padrão (PDM)', registro.pdm_nome],
          ['Classe', registro.classe_nome],
          ['Quantidade', num(registro.quantidade, 4) + ' ' + (registro.unidade_fornecimento || '')],
          ['Valor unitário', brl(registro.valor_unitario)],
          ['Valor total', brl(registro.valor_total)],
          ['Fornecedor vencedor', registro.fornecedor],
          ['CNPJ do fornecedor', registro.cnpj_fornecedor],
          ['Porte do fornecedor', registro.porte_fornecedor],
          ['Marca', registro.marca],
          ['Situação do resultado', registro.situacao],
          ['Objeto da compra', registro.objeto],
          ['Fonte do dado', registro.fonte],
          ['Chave de deduplicação', registro.chave]
        ];
        var html = '<h3 style="margin-bottom:12px">Detalhes da contratação</h3>';
        html += '<dl>' + campos.filter(function (par) { return par[1]; }).map(function (par) {
          return '<dt>' + esc(par[0]) + '</dt><dd>' + esc(par[1]) + '</dd>';
        }).join('') + '</dl>';
        if (registro.link) {
          html += '<p style="margin-top:16px"><a class="mk-btn mk-btn-principal" href="' +
            esc(registro.link) + '" target="_blank" rel="noopener">' +
            '<i class="fa-solid fa-arrow-up-right-from-square"></i> Abrir a contratação no PNCP</a></p>';
        }
        var numCompra = registro.numero_contratacao || registro.numero_controle_pncp || '';
        if (/^\d{14}-1-\d+\/\d{4}$/.test(numCompra)) {
          html += '<div style="margin-top:14px; padding-top:12px; border-top:1px solid #E2E8F0;">' +
            '<button type="button" class="mk-btn mk-btn-claro" id="btn-auditar-itens-pncp" data-num="' + esc(numCompra) + '">' +
            '<i class="fa-solid fa-list-check"></i> Auditar itens homologados desta compra (PNCP)</button>' +
            '<div id="modal-itens-pncp" style="margin-top:10px;"></div></div>';
        }
        $('#modal-conteudo').innerHTML = html;
        $('#modal-detalhe').hidden = false;

        var btnItens = $('#btn-auditar-itens-pncp');
        if (btnItens) {
          btnItens.addEventListener('click', function () {
            var box = $('#modal-itens-pncp');
            btnItens.disabled = true;
            btnItens.innerHTML = '<i class="fa-solid fa-circle-notch fa-spin"></i> Consultando itens no PNCP...';
            fetchJSON('/mercado/api/itens-compra?numero_controle=' + encodeURIComponent(btnItens.dataset.num))
              .then(function (resp) {
                var itens = resp.itens || [];
                if (!itens.length) {
                  box.innerHTML = '<p class="mk-mini">Nenhum item retornado pelo PNCP para esta compra.</p>';
                  return;
                }
                var linhas = itens.map(function (it) {
                  return '<tr>' +
                    '<td>' + esc(it.numero_item) + '</td>' +
                    '<td>' + esc((it.descricao || '').substr(0, 90)) + '</td>' +
                    '<td class="num">' + (it.quantidade_homologada !== null ? num(it.quantidade_homologada, 2) : num(it.quantidade_estimada, 2)) + ' ' + esc(it.unidade) + '</td>' +
                    '<td class="num">' + (it.valor_unitario_homologado !== null ? brl(it.valor_unitario_homologado) : '—') + '</td>' +
                    '<td class="num"><strong>' + (it.valor_total_homologado !== null ? brl(it.valor_total_homologado) : brl(it.valor_total_estimado)) + '</strong></td>' +
                    '<td>' + esc(it.fornecedor || '—') + '</td>' +
                    '</tr>';
                }).join('');
                box.innerHTML = '<div class="mk-mini" style="margin-bottom:6px;">Exibindo ' + itens.length + ' de ' + resp.total_itens + ' item(ns) da compra:</div>' +
                  '<div class="mk-tabela-scroll"><table class="mk-tabela"><thead><tr>' +
                  '<th>#</th><th>Descrição do item</th><th class="num">Qtd</th>' +
                  '<th class="num">Vlr Unit.</th><th class="num">Total</th><th>Fornecedor vencedor</th>' +
                  '</tr></thead><tbody>' + linhas + '</tbody></table></div>';
              })
              .catch(function (erro) {
                box.innerHTML = '<p class="mk-mini" style="color:#991B1B;">' + esc(erro.message) + '</p>';
              })
              .then(function () {
                btnItens.disabled = false;
                btnItens.innerHTML = '<i class="fa-solid fa-list-check"></i> Atualizar itens homologados (PNCP)';
              });
          });
        }
      }).catch(function (erro) {
        aviso('erro', 'Não foi possível carregar os detalhes: ' + esc(erro.message));
      });
  }

  function fecharModal() {
    var modal = $('#modal-detalhe');
    if (modal) modal.hidden = true;
  }

  /* ----------------------------- abas executivas -------------------------- */
  var abaAtiva = 'geral';
  var anoAtivo = null;
  var usuarioEscolheuAba = false;

  function redimensionarGraficos() {
    setTimeout(function () {
      Object.keys(estado.charts || {}).forEach(function (id) {
        try { estado.charts[id].resize(); } catch (e) { }
      });
    }, 60);
  }

  function ativarAba(aba, escolhaManual) {
    if (escolhaManual) usuarioEscolheuAba = true;
    abaAtiva = aba || 'geral';

    var nav = $('#mk-tabs-nav');
    if (nav) nav.hidden = false;

    $$('#mk-tabs-nav .mk-tab-btn').forEach(function (btn) {
      btn.classList.toggle('ativo', btn.dataset.aba === abaAtiva);
    });

    $$('.mk-tab-panel').forEach(function (painel) {
      var visivel = (painel.dataset.abaPanel === abaAtiva);
      painel.style.display = visivel ? '' : 'none';
      if (visivel) painel.hidden = false;
    });

    if (abaAtiva === 'anos') {
      atualizarSubtabsAnos();
    }
    redimensionarGraficos();
  }

  function selecionarAno(ano) {
    anoAtivo = String(ano);
    $$('#mk-anos-tabs .mk-ano-tab').forEach(function (btn) {
      btn.classList.toggle('ativo', btn.dataset.ano === anoAtivo);
    });
    $$('#blocos-anuais > .mk-bloco').forEach(function (bloco) {
      bloco.style.display = (bloco.id === 'bloco-' + anoAtivo) ? '' : 'none';
    });
    redimensionarGraficos();
  }

  function atualizarSubtabsAnos() {
    var container = $('#mk-anos-tabs');
    if (!container) return;
    var blocos = $$('#blocos-anuais > .mk-bloco');
    if (!blocos.length) {
      container.innerHTML = '';
      return;
    }

    var anos = blocos.map(function (b) {
      return b.id.replace('bloco-', '');
    }).sort(function (a, b) { return Number(b) - Number(a); });

    if (!anoAtivo || anos.indexOf(anoAtivo) === -1) {
      anoAtivo = anos[0];
    }

    container.innerHTML = anos.map(function (ano) {
      return '<button type="button" class="mk-ano-tab' + (ano === anoAtivo ? ' ativo' : '') +
        '" data-ano="' + esc(ano) + '"><i class="fa-solid fa-calendar"></i> ' + esc(ano) + '</button>';
    }).join('');

    container.querySelectorAll('.mk-ano-tab').forEach(function (btn) {
      btn.addEventListener('click', function () {
        selecionarAno(btn.dataset.ano);
      });
    });

    selecionarAno(anoAtivo);
  }

  function ligarAbasExecutivas() {
    $$('#mk-tabs-nav .mk-tab-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        ativarAba(btn.dataset.aba, true);
      });
    });

    var form = $('#form-mercado');
    if (form) {
      form.addEventListener('submit', function () {
        usuarioEscolheuAba = false;
        anoAtivo = null;
        var nav = $('#mk-tabs-nav');
        if (nav) nav.hidden = true;
        $$('.mk-tab-panel').forEach(function (p) { p.style.display = 'none'; });
      });
    }

    var blocosAnuais = $('#blocos-anuais');
    if (blocosAnuais && typeof MutationObserver !== 'undefined') {
      new MutationObserver(function () {
        var temBlocos = $$('#blocos-anuais > .mk-bloco').length > 0;
        if (temBlocos) {
          atualizarSubtabsAnos();
          if (!usuarioEscolheuAba && $('#painel-geral') && $('#painel-geral').hidden) {
            ativarAba('anos', false);
          }
        }
      }).observe(blocosAnuais, { childList: true });
    }

    var painelGeral = $('#painel-geral');
    if (painelGeral && typeof MutationObserver !== 'undefined') {
      new MutationObserver(function () {
        if (!painelGeral.hidden && !usuarioEscolheuAba) {
          ativarAba('geral', false);
        }
      }).observe(painelGeral, { attributes: true, attributeFilter: ['hidden'] });
    }
  }

  /* --------------------------------- init --------------------------------- */
  function iniciar() {
    ligarEventos();
    ligarHistorico();
    ligarAbasExecutivas();
    atualizarResumoUfs();
    sincronizarChipsRegiao();
    if (!CFG.catalogoPronto) {
      var botao = $('#btn-sincronizar');
      if (botao) botao.classList.add('mk-pulsar');
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', iniciar);
  } else {
    iniciar();
  }
})();