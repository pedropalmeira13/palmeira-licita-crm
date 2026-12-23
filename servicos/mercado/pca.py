# -*- coding: utf-8 -*-
"""
Plano de Contratações Anual (PCA) — leitura local das planilhas CSV oficiais do PNCP
salvas nas pastas pca/2026 e pca/2027 (baixadas via baixar_pca.py), com suporte a
Segmentos Padrão (Classes CATMAT + Dicionário de Termos CATMAT/CATSERV + Exclusões).
"""

import csv
import html
import logging
import os
import re
import time

from . import catalogo
from . import config_mercado as cfg

logger = logging.getLogger('mercado.pca')

# Raiz do projeto -> pasta pca/
_BASE_PROJETO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
PASTA_PCA_RAIZ = os.path.join(_BASE_PROJETO, 'pca')


SEGMENTOS_MERCADO = [
    # =========================================================================
    # RAMO 1: PRODUTOS / MATERIAIS (FORNECIMENTO — CLASSES CATMAT FSC 4 DÍGITOS)
    # =========================================================================
    {
        'id': 'eletrica_iluminacao',
        'tipo': 'material',
        'nome': 'Material Elétrico e Iluminação (Fornecimento)',
        'termos_busca': ['material eletrico'],
        'classes': [
            '5920', '5925', '5930', '5935', '5970', '5975',
            '6110', '6120', '6145', '6150', '6210', '6230', '6240', '6250',
        ],
        'termos_pca': [
            'material eletrico', 'materiais eletricos', 'fio eletrico', 'cabo eletrico',
            'cabo flexivel', 'cabo pp', 'cabo de cobre', 'fio flexivel', 'disjuntor',
            'eletroduto', 'conduite', 'caixa de passagem', 'canaleta eletrica',
            'tomada', 'interruptor', 'plugue', 'extensao eletrica',
            'luminaria led', 'lampada led', 'refletor led', 'luminaria', 'lampada',
            'quadro de distribuicao', 'quadro eletrico', 'painel eletrico',
            'transformador', 'contator', 'rele', 'fita isolante',
            'poste de iluminacao', 'no-break', 'nobreak', 'estabilizador', 'reator',
            'soquete', 'bocal', 'fusivel', 'conector eletrico', 'barramento eletrico',
            'sensor de presenca', 'fotocelula', 'dispositivo dps',
        ],
        'exclusoes': [
            'veiculo eletrico', 'carro eletrico', 'moto eletrica', 'bicicleta eletrica',
            'cerca eletrica', 'bisturi eletrico', 'cadeira de rodas', 'cama eletrica',
            'poltrona eletrica', 'fotovoltaica', 'fotovoltaico', 'usina solar',
            'eficientizacao energetica', 'manutencao de iluminacao', 'iluminacao publica',
            'manutencao predial', 'almoxarifado virtual', 'outsourcing', 'prestacao de servico',
            'farol automotivo', 'lanterna traseira', 'cabo de rede', 'cabo utp',
            'fibra optica', 'cabo hdmi', 'cabo usb', 'ressonancia magnetica', 'tomografo',
        ],
        'gatilhos': [
            'material eletrico', 'materiais eletricos', 'disjuntor', 'cabo eletrico',
            'cabo flexivel', 'cabo pp', 'cabo de cobre', 'fio eletrico', 'fio flexivel',
            'luminaria', 'lampada', 'refletor led', 'eletroduto', 'conduite',
            'tomada', 'interruptor', 'transformador', 'contator', 'quadro de distribuicao',
            'quadro eletrico', 'fita isolante', 'fusivel', 'reator', 'soquete',
            'conector eletrico', 'barramento eletrico', 'fotocelula', 'estabilizador',
        ],
    },
    {
        'id': 'hidraulica_saneamento',
        'tipo': 'material',
        'nome': 'Material Hidráulico, Bombas e Saneamento',
        'termos_busca': ['material hidraulico', 'motobomba'],
        'classes': ['4320', '4510', '4540', '4710', '4720', '4730', '4810', '4820'],
        'termos_pca': [
            'material hidraulico', 'materiais hidraulicos', 'tubo pvc', 'tubo de pvc',
            'tubo ppr', 'tubo pead', 'tubo galvanizado', 'tubo de esgoto',
            'conexao pvc', 'conexao hidraulica', 'registro de gaveta', 'registro de esfera',
            'registro de pressao', 'valvula de retencao', 'valvula de descarga',
            'bomba submersa', 'motobomba', 'bomba centrifuga', 'bomba dagua',
            'bomba d agua', 'bomba de agua', 'bomba de recalque', 'pressurizador',
            'hidrometro', 'torneira', 'sifao', 'caixa dagua', 'caixa d agua',
            'reservatorio de agua', 'vaso sanitario', 'caixa acoplada', 'lavatorio',
            'ralo', 'boia', 'veda rosca', 'adesivo pvc', 'cola pvc',
            'mangueira hidraulica', 'flange', 'joelho pvc', 'luva pvc', 'cap pvc',
            'chuveiro', 'ducha',
        ],
        'exclusoes': [
            'oleo hidraulico', 'fluido hidraulico', 'escavadeira', 'retroescavadeira',
            'macaco hidraulico', 'bomba de combustivel', 'bomba injetora',
            'bomba de infusao', 'bomba de leite', 'bomba de insulina', 'bomba de vacuo medica',
            'seringa', 'tubo endotraqueal', 'tubo de ensaio', 'tubo de coleta',
            'manutencao predial', 'execucao de obra', 'obra de saneamento',
            'rede de esgoto', 'prestacao de servico', 'almoxarifado virtual',
        ],
        'gatilhos': [
            'hidraulic', 'tubo pvc', 'tubo de pvc', 'tubo esgoto', 'tubo ppr',
            'tubo pead', 'tubo galvanizado', 'tubulacao', 'conexao pvc', 'conexao hidraulica',
            'motobomba', 'bomba submersa', 'bomba centrifuga', 'bomba dagua',
            'bomba d agua', 'bomba de agua', 'bomba de recalque', 'pressurizador',
            'valvula de retencao', 'valvula de descarga', 'registro de gaveta',
            'registro de esfera', 'registro de pressao', 'torneira', 'hidrometro',
            'sifao', 'caixa dagua', 'caixa d agua', 'vaso sanitario', 'joelho pvc',
            'luva pvc', 'flange', 'mangueira hidraulica',
        ],
    },
    {
        'id': 'lubrificantes_graxas',
        'tipo': 'material',
        'nome': 'Óleos, Lubrificantes e Graxas',
        'termos_busca': ['oleo lubrificante', 'graxa lubrificante'],
        'classes': ['9150'],
        'termos_pca': [
            'oleo lubrificante', 'oleos lubrificantes', 'oleo motor', 'oleo de motor',
            'oleo hidraulico', 'oleo de cambio', 'oleo transmissao', 'oleo sintetico',
            'oleo mineral', 'oleo 15w40', 'oleo 5w30', 'oleo 10w40', 'oleo 20w50',
            'oleo 5w40', 'oleo 2t', 'oleo 4t', 'oleo sae', 'oleo atf', 'oleo de corte',
            'graxa lubrificante', 'fluido de freio', 'fluido hidraulico',
            'aditivo radiador', 'arla 32', 'desengripante',
            'lubrificante automotivo', 'lubrificante industrial',
            'graxa automotiva', 'graxa industrial',
        ],
        'exclusoes': [
            'oleo de soja', 'oleo comestivel', 'oleo de cozinha', 'oleo de girassol',
            'oleo de milho', 'oleo de oliva', 'azeite', 'oleo essencial',
            'oleo corporal', 'oleo de amendoa', 'oleo de coco',
            'oleo mineral medicinal', 'lubrificante odontologico',
            'oleo diesel', 'gasolina', 'etanol', 'combustivel',
            'manutencao de frota', 'manutencao de veiculos', 'gestao de frota',
            'troca de oleo', 'prestacao de servico',
        ],
        'gatilhos': [
            'lubrific', 'graxa', 'arla 32', 'arla32', 'oleo motor', 'oleo de motor',
            'oleo hidraulico', 'oleo de cambio', 'oleo transmissao', 'oleo sintetico',
            'oleo 15w40', 'oleo 5w30', 'oleo 10w40', 'oleo 20w50', 'oleo sae',
            'oleo atf', 'fluido de freio', 'fluido hidraulico', 'aditivo radiador',
            'desengripante',
        ],
    },
    {
        'id': 'epi_seguranca',
        'tipo': 'material',
        'nome': 'EPI — Equipamentos de Proteção Individual',
        'termos_busca': ['equipamento de protecao individual', 'epi'],
        'classes': ['4240', '8415'],
        'termos_pca': [
            'equipamento de protecao individual', 'equipamentos de protecao individual',
            'epi', 'luva de protecao', 'luva de seguranca', 'luva nitrilica', 'luva de raspa',
            'luva vaqueta', 'luva pigmentada', 'luva isolante',
            'bota de seguranca', 'botina de seguranca', 'calcado de seguranca',
            'bota pvc', 'botina com biqueira', 'capacete de seguranca',
            'oculos de protecao', 'oculos de seguranca', 'oculos ampla visao',
            'protetor facial', 'protetor auricular', 'abafador de ruido',
            'cinto paraquedista', 'cinturao de seguranca', 'talabarte', 'trava quedas',
            'mascara pff2', 'mascara respiratoria', 'respirador', 'respirador semifacial',
            'colete refletivo', 'avental de raspa', 'perneira de seguranca',
            'mangote de raspa', 'capa de chuva', 'creme protetor',
        ],
        'exclusoes': [
            'luva cirurgica', 'luva de procedimento', 'luva esteril', 'luva latex procedimento',
            'mascara cirurgica', 'mascara descartavel hospitalar', 'colete balistico',
            'colete a prova de balas', 'uniforme escolar', 'fardamento', 'jaleco',
            'medicina do trabalho', 'exame ocupacional', 'pcmso', 'pgr',
            'prestacao de servico', 'treinamento nr', 'extintor', 'alarme de incendio',
        ],
        'gatilhos': [
            'epi', 'protecao individual', 'capacete de seguranca', 'botina',
            'bota de seguranca', 'calcado de seguranca', 'bota pvc', 'protetor auricular',
            'abafador de ruido', 'cinto paraquedista', 'cinturao de seguranca',
            'talabarte', 'trava quedas', 'oculos de protecao', 'oculos de seguranca',
            'protetor facial', 'luva de seguranca', 'luva de protecao', 'luva de raspa',
            'luva vaqueta', 'luva pigmentada', 'luva isolante', 'luva nitrilica',
            'mascara pff2', 'respirador', 'colete refletivo', 'avental de raspa',
            'perneira', 'mangote',
        ],
    },
    {
        'id': 'ferramentas_manuais_eletricas',
        'tipo': 'material',
        'nome': 'Ferramentas Manuais e Elétricas',
        'termos_busca': ['ferramentas manuais', 'ferramentas eletricas'],
        'classes': ['5110', '5120', '5130', '5133', '5136', '5140', '5180', '5210', '5220', '5280'],
        'termos_pca': [
            'ferramenta manual', 'ferramentas manuais', 'ferramenta eletrica',
            'ferramentas eletricas', 'furadeira', 'parafusadeira', 'esmerilhadeira',
            'martelete', 'serra circular', 'serra marmore', 'serra tico tico',
            'serra sabre', 'lixadeira', 'tupia', 'plaina', 'soprador termico',
            'maquina de solda', 'inversora de solda', 'compressor de ar',
            'rocadeira', 'motosserra', 'jogo de chaves', 'chave de fenda',
            'chave phillips', 'chave combinada', 'chave allen', 'chave inglesa',
            'chave de boca', 'chave estrela', 'chave grifo', 'chave de impacto',
            'alicate', 'martelo', 'marreta', 'broca', 'caixa de ferramentas',
            'trena', 'paquimetro', 'nivel a laser', 'multimetro', 'alicate amperimetro',
            'enxada', 'pa de bico', 'picareta', 'cavadeira', 'tesoura de poda',
            'esquadro', 'formao', 'arco de serra', 'serrote',
        ],
        'exclusoes': [
            'software', 'ferramenta de gestao', 'ferramenta digital', 'ferramenta de ti',
            'ferramenta web', 'ferramenta de busca', 'ferramenta de analise',
            'ferramenta tecnologica', 'licenca de uso', 'prestacao de servico',
            'locacao de equipamento', 'manutencao de ferramentas',
            'broca odontologica', 'broca cirurgica', 'broca diamantada odontologica',
            'alicate ortodontico', 'alicate de cuticula', 'martelo de reflexo',
            'serra cirurgica', 'pinca cirurgica',
        ],
        'gatilhos': [
            'ferramenta', 'furadeira', 'parafusadeira', 'esmerilhadeira', 'martelete',
            'alicate', 'chave de fenda', 'chave phillips', 'chave combinada',
            'chave allen', 'chave inglesa', 'chave de boca', 'chave estrela',
            'chave grifo', 'chave de impacto', 'serra circular', 'serra marmore',
            'serra tico', 'serra sabre', 'lixadeira', 'martelo', 'marreta', 'broca',
            'trena', 'paquimetro', 'multimetro', 'nivel a laser', 'enxada', 'picareta',
            'motosserra', 'rocadeira', 'serrote', 'arco de serra', 'maquina de solda',
            'inversora de solda', 'soprador termico', 'plaina',
        ],
    },
    {
        'id': 'ferragens_fixacao',
        'tipo': 'material',
        'nome': 'Ferragens, Fixação e Abrasivos',
        'termos_busca': ['ferragens', 'parafusos'],
        'classes': [
            '5305', '5306', '5307', '5310', '5315', '5320',
            '5325', '5330', '5340', '5345', '5350', '5360', '5365',
        ],
        'termos_pca': [
            'ferragem', 'ferragens', 'parafuso', 'parafusos', 'porca', 'arruela',
            'prego', 'rebite', 'bucha de fixacao', 'chumbador', 'barra roscada',
            'cadeado', 'fechadura', 'dobradica', 'trinco', 'rodizio', 'abracadeira',
            'disco de corte', 'disco de desbaste', 'lixa dagua', 'lixa para madeira',
            'lixa para ferro', 'material abrasivo', 'junta de vedacao', 'retentor', 'mola',
        ],
        'exclusoes': [
            'parafuso osseo', 'parafuso ortopedico', 'parafuso cirurgico',
            'parafuso de titanio', 'implante', 'protese', 'ortoped', 'cirurgic',
            'odontologic', 'lixa de unha', 'lixa para pes',
            'prestacao de servico', 'obra de engenharia', 'execucao de obra',
            'almoxarifado virtual', 'manutencao predial',
        ],
        'gatilhos': [
            'ferragem', 'ferragens', 'parafuso', 'porca', 'arruela', 'prego',
            'fechadura', 'cadeado', 'dobradica', 'rebite', 'chumbador',
            'bucha de fixacao', 'barra roscada', 'abracadeira', 'disco de corte',
            'disco de desbaste', 'abrasivo', 'lixa dagua', 'lixa para madeira',
            'lixa para ferro', 'lixa ferro', 'lixa massa', 'trinco', 'rodizio',
            'junta de vedacao', 'retentor',
        ],
    },
    {
        'id': 'climatizacao_refrigeracao',
        'tipo': 'material',
        'nome': 'Equipamentos de Climatização e Refrigeração',
        'termos_busca': ['aparelho de ar condicionado', 'condicionador de ar'],
        'classes': ['4110', '4120', '4130', '4140', '4150'],
        'termos_pca': [
            'ar condicionado', 'aparelho de ar condicionado', 'condicionador de ar',
            'ar condicionado split', 'ar condicionado janela', 'ar condicionado cassete',
            'ar condicionado piso teto', 'split inverter', 'climatizador',
            'cortina de ar', 'camara fria', 'gas refrigerante',
            'compressor de ar condicionado', 'ventilador industrial',
            'ventilador de parede', 'ventilador de coluna', 'ventilador de teto',
            'circulador de ar', 'exaustor', 'bebedouro industrial', 'bebedouro',
            'purificador de agua', 'refrigerador', 'freezer', 'geladeira', 'frigobar',
        ],
        'exclusoes': [
            'compressor de ar comprimido', 'pneu', 'pmoc', 'manutencao preventiva',
            'manutencao corretiva', 'manutencao de ar condicionado', 'manutencao de refrigeracao',
            'prestacao de servico', 'higienizacao de ar', 'limpeza de ar condicionado',
            'locacao de ar condicionado', 'ventilador pulmonar', 'ventilador mecanico',
            'respirador hospitalar', 'camara de vacina', 'refrigerador de vacina',
            'ultrafreezer', 'ar condicionado veicular', 'ar condicionado automotivo',
        ],
        'gatilhos': [
            'ar condicionado', 'condicionador de ar', 'climatizador', 'split inverter',
            'cortina de ar', 'exaustor', 'ventilador de parede', 'ventilador de teto',
            'ventilador de coluna', 'ventilador industrial', 'ventilador oscilante',
            'circulador de ar', 'camara fria', 'gas refrigerante', 'bebedouro',
            'purificador de agua', 'refrigerador', 'freezer', 'geladeira', 'frigobar',
        ],
    },
    {
        'id': 'construcao_civil',
        'tipo': 'material',
        'nome': 'Materiais de Construção Civil',
        'termos_busca': ['material de construcao'],
        'classes': ['5510', '5610', '5620', '5630', '5640', '5650', '5660', '5670', '5680', '8010'],
        'termos_pca': [
            'material de construcao', 'materiais de construcao', 'cimento portland',
            'cimento', 'cal hidratada', 'argamassa', 'rejunte', 'areia lavada',
            'areia media', 'areia fina', 'pedra brita', 'tijolo', 'bloco de concreto',
            'bloco ceramico', 'telha', 'telha fibrocimento', 'telha metalica',
            'tinta acrilica', 'tinta esmalte', 'tinta latex', 'tinta pva', 'tinta piso',
            'verniz', 'selador', 'solvente', 'thinner', 'impermeabilizante',
            'manta asfaltica', 'piso ceramico', 'porcelanato', 'azulejo',
            'vergalhao', 'aco ca-50', 'malha pop', 'arame recozido', 'arame farpado',
            'tela soldada', 'perfil metalico', 'metalon', 'madeira serrada',
            'compensado', 'madeirite', 'gesso acartonado', 'drywall', 'massa corrida',
            'forro pvc', 'porta de madeira', 'janela aluminio', 'vidro temperado',
        ],
        'exclusoes': [
            'tinta para impressora', 'tinta impressora', 'cartucho de tinta', 'refil de tinta',
            'toner', 'tinta guache', 'tinta acrilica escolar', 'tinta para tecido',
            'tinta para carimbo', 'obra de engenharia', 'execucao de obra', 'reforma predial',
            'construcao de', 'pavimentacao', 'manutencao predial', 'prestacao de servico',
            'almoxarifado virtual', 'cimento cirurgico', 'cimento odontologico',
            'cimento ortopedico', 'cimento endodontico', 'gesso ortopedico',
            'atadura gessada', 'areia para gato',
        ],
        'gatilhos': [
            'material de construcao', 'materiais de construcao', 'cimento', 'cal hidratada',
            'argamassa', 'rejunte', 'tinta acrilica', 'tinta esmalte', 'tinta latex',
            'tinta pva', 'tinta piso', 'verniz', 'impermeabilizante', 'manta asfaltica',
            'tijolo', 'bloco de concreto', 'bloco ceramico', 'telha', 'areia lavada',
            'areia media', 'areia fina', 'pedra brita', 'brita', 'porcelanato',
            'piso ceramico', 'azulejo', 'vergalhao', 'drywall', 'massa corrida',
            'madeira serrada', 'compensado', 'madeirite', 'forro pvc', 'arame farpado',
        ],
    },
    {
        'id': 'automotivo_pecas',
        'tipo': 'material',
        'nome': 'Peças e Filtros Automotivos',
        'termos_busca': ['pecas automotivas', 'pecas para veiculos'],
        'classes': [
            '2510', '2520', '2530', '2540', '2590',
            '2910', '2920', '2930', '2940', '2990',
        ],
        'termos_pca': [
            'pecas automotivas', 'pecas para veiculos', 'autopecas', 'peca automotiva',
            'peca para veiculo', 'pecas de reposicao automotiva',
            'filtro de oleo', 'filtro de ar automotivo', 'filtro de combustivel',
            'filtro de cabine', 'elemento filtrante',
            'pastilha de freio', 'disco de freio', 'lona de freio', 'tambor de freio',
            'cilindro mestre', 'amortecedor', 'correia dentada', 'correia alternador',
            'embreagem', 'kit embreagem', 'radiador', 'alternador', 'motor de partida',
            'vela de ignicao', 'cabo de vela', 'bobina ignicao', 'bico injetor',
            'bomba de combustivel', 'junta de cabecote', 'bieleta', 'terminal de direcao',
            'pivo suspensao', 'bandeja suspensao', 'rolamento de roda', 'cubo de roda',
            'escapamento', 'catalisador', 'palheta limpador', 'farol automotivo',
            'lanterna veicular', 'retrovisor', 'para choque', 'parabrisa',
        ],
        'exclusoes': [
            'veiculo zero km', 'aquisicao de veiculo', 'compra de veiculo',
            'automovel', 'caminhao', 'ambulancia', 'onibus', 'motocicleta', 'trator',
            'locacao de veiculo', 'manutencao de frota', 'manutencao de veiculos',
            'gestao de frota', 'alinhamento e balanceamento', 'seguro veicular',
            'prestacao de servico', 'pneu', 'pneus', 'bateria automotiva',
            'filtro de agua', 'filtro de cafe', 'filtro de papel', 'filtro bacteriano',
            'filtro hepa', 'filtro solar', 'peca de vestuario', 'peca de carne',
            'aeronave', 'helicoptero', 'embarcacao',
        ],
        'gatilhos': [
            'pecas automotiv', 'peca automotiv', 'autopecas', 'pecas para veiculo',
            'peca para veiculo', 'filtro de oleo', 'filtro de combustivel',
            'filtro de cabine', 'filtro de ar automotivo', 'amortecedor',
            'pastilha de freio', 'disco de freio', 'lona de freio', 'correia dentada',
            'embreagem', 'radiador', 'alternador', 'motor de partida', 'vela de ignicao',
            'bomba de combustivel', 'bieleta', 'terminal de direcao', 'pivo suspensao',
            'palheta limpador', 'escapamento', 'catalisador', 'bico injetor',
            'bobina ignicao', 'rolamento de roda', 'farol automotivo', 'retrovisor',
        ],
    },
    {
        'id': 'automotivo_pneus',
        'tipo': 'material',
        'nome': 'Pneus e Câmaras de Ar',
        'termos_busca': ['pneus', 'pneu automotivo'],
        'classes': ['2610', '2630', '2640'],
        'termos_pca': [
            'pneu', 'pneus', 'pneu automotivo', 'pneu caminhao', 'pneu agricola',
            'pneu terraplenagem', 'pneu motocicleta', 'pneu radial', 'pneu aro',
            'pneu de carga', 'pneu de passeio', 'pneu onibus', 'pneu trator',
            'pneu retroescavadeira', 'camara de ar', 'protetor de camara',
            'banda de rodagem', 'valvula para pneu',
        ],
        'exclusoes': [
            'recapagem', 'recauchutagem', 'borracharia', 'alinhamento e balanceamento',
            'manutencao de frota', 'manutencao de veiculos', 'gestao de frota',
            'locacao de veiculo', 'aquisicao de veiculo', 'prestacao de servico',
            'ferramenta pneumatica', 'valvula pneumatica', 'cilindro pneumatico',
            'chave pneumatica', 'grampeador pneumatico', 'parafusadeira pneumatica',
            'martelo pneumatico', 'compressor pneumatico', 'litotripsia pneumatica',
            'manguito pneumatico', 'cadeira de rodas', 'bicicleta',
        ],
        'gatilhos': ['pneu', 'pneus', 'pneumatico', 'camara de ar', 'protetor de camara', 'banda de rodagem'],
    },
    {
        'id': 'automotivo_baterias',
        'tipo': 'material',
        'nome': 'Baterias Automotivas e Estacionárias',
        'termos_busca': ['bateria automotiva', 'bateria estacionaria'],
        'classes': ['6140'],
        'termos_pca': [
            'bateria automotiva', 'baterias automotivas', 'bateria veicular',
            'bateria estacionaria', 'bateria selada', 'bateria para nobreak',
            'bateria nobreak', 'bateria de nobreak', 'bateria 12v',
            'bateria 60ah', 'bateria 70ah', 'bateria 100ah', 'bateria 150ah',
            'bateria 180ah', 'bateria caminhao', 'bateria moto', 'acumulador eletrico',
        ],
        'exclusoes': [
            'bateria de notebook', 'bateria notebook', 'bateria de celular', 'bateria smartphone',
            'bateria de radio', 'bateria radio', 'bateria drone', 'bateria de drone',
            'bateria desfibrilador', 'bateria dea', 'bateria monitor multiparametro',
            'bateria cardioversor', 'bateria aparelho auditivo', 'bateria instrumento musical',
            'bateria musical', 'bateria de cozinha', 'pilha alcalina', 'pilha aa', 'pilha aaa',
            'manutencao de frota', 'manutencao de veiculos', 'prestacao de servico',
            'descarte de bateria',
        ],
        'gatilhos': [
            'bateria automotiva', 'baterias automotivas', 'bateria estacionaria',
            'bateria veicular', 'bateria selada', 'bateria para nobreak',
            'bateria nobreak', 'bateria de nobreak', 'bateria 12v',
            'bateria 60ah', 'bateria 70ah', 'bateria 100ah', 'bateria 150ah',
            'bateria 180ah', 'bateria caminhao', 'bateria moto', 'acumulador eletrico',
        ],
    },
    {
        'id': 'ti_informatica_redes',
        'tipo': 'material',
        'nome': 'Equipamentos de TI, Informática e Redes',
        'termos_busca': ['equipamento de informatica', 'computador'],
        'classes': ['7010', '7020', '7021', '7025', '7035', '7045', '7050'],
        'termos_pca': [
            'computador', 'microcomputador', 'notebook', 'ultrabook', 'chromebook',
            'desktop', 'all in one', 'tablet', 'workstation', 'estacao de trabalho',
            'monitor led', 'monitor lcd', 'monitor de video', 'monitor computador',
            'impressora laser', 'impressora jato de tinta', 'impressora multifuncional',
            'impressora termica', 'impressora de etiquetas', 'multifuncional', 'scanner',
            'servidor de rede', 'servidor', 'storage', 'firewall',
            'equipamento seguranca rede', 'switch de rede', 'switch', 'roteador',
            'access point', 'ponto de acesso', 'cabo de rede', 'cabo utp', 'cat6', 'cat5e',
            'patch cord', 'patch panel', 'rack de rede', 'rack servidor', 'transceiver',
            'hd externo', 'disco rigido', 'ssd', 'nvme', 'memoria ram',
            'placa mae', 'processador', 'placa de video', 'fonte atx', 'gabinete',
            'teclado', 'mouse', 'headset', 'webcam', 'pendrive', 'pen drive',
            'cartao de memoria', 'leitor de codigo de barras', 'coletor de dados',
            'suprimento de informatica', 'toner', 'cartucho de tinta',
            'cilindro de imagem', 'unidade de imagem', 'projetor multimidia', 'datashow',
        ],
        'exclusoes': [
            'ressonancia magnetica', 'tomografo', 'tomografia', 'raio x', 'raios x', 'raio-x',
            'radiografia', 'mamografo', 'ultrassonografia', 'ultrassom', 'ecocardiografo',
            'eletrocardiografo', 'desfibrilador', 'cardioversor', 'oximetro',
            'ventilador pulmonar', 'monitor multiparametro', 'monitor multiparametrico',
            'monitor cardiaco', 'monitor fetal', 'monitor de sinais vitais',
            'equipamento medico', 'uso medico', 'hospitalar', 'odontologic', 'cirurgic',
            'laboratorial', 'detector de arma', 'detector de metal', 'detector de explosivo',
            'scanner corporal', 'scanner de bagagem', 'inspecao por raio',
            'radiocomunicacao', 'comunicacao por radio', 'radio transceptor',
            'walkie talkie', 'televisao', 'transmissor de tv', 'antena parabolica',
            'drone', 'aeronave', 'radar', 'urna eletronica', 'catraca', 'cancela', 'semaforo',
            'desenvolvimento de software', 'fabrica de software', 'suporte tecnico',
            'service desk', 'outsourcing de impressao', 'locacao de impressora',
            'locacao de computador', 'locacao de notebook', 'locacao de equipamento',
            'licenca de software', 'assinatura de software', 'computacao em nuvem',
            'link de internet', 'prestacao de servico', 'manutencao de computador',
            'manutencao de impressora', 'recarga de toner',
        ],
        'gatilhos': [
            'informatica', 'computador', 'microcomputador', 'notebook', 'ultrabook',
            'chromebook', 'tablet', 'desktop', 'workstation', 'all in one',
            'estacao de trabalho', 'servidor', 'storage', 'switch', 'roteador',
            'access point', 'firewall', 'equipamento seguranca rede',
            'impressora', 'multifuncional', 'scanner', 'toner', 'cartucho de tinta',
            'monitor led', 'monitor lcd', 'monitor de video', 'monitor computador',
            'teclado', 'mouse', 'ssd', 'hd externo', 'disco rigido', 'memoria ram',
            'pendrive', 'pen drive', 'webcam', 'headset', 'cabo de rede', 'cabo utp',
            'patch cord', 'patch panel', 'cat6', 'cat5e', 'placa mae', 'placa de video',
            'leitor de codigo de barras', 'projetor multimidia', 'datashow',
        ],
    },
    {
        'id': 'limpeza_higiene',
        'tipo': 'material',
        'nome': 'Materiais de Limpeza, Higiene e Descartáveis',
        'termos_busca': ['material de limpeza', 'material de higiene'],
        'classes': ['7910', '7920', '7930', '8520', '8530', '8540'],
        'termos_pca': [
            'material de limpeza', 'materiais de limpeza', 'produto de limpeza',
            'detergente', 'desinfetante', 'agua sanitaria', 'cloro', 'hipoclorito',
            'sabao em po', 'sabao liquido', 'amaciante', 'alvejante',
            'limpa vidro', 'limpador multiuso', 'desengordurante', 'cera liquida',
            'lustra moveis', 'odorizador', 'sabonete liquido', 'sabonete',
            'alcool 70', 'alcool gel', 'papel higienico', 'papel toalha', 'guardanapo',
            'saco de lixo', 'saco para lixo', 'vassoura', 'rodo', 'pano de chao',
            'flanela', 'pano multiuso', 'esponja', 'fibra de limpeza', 'la de aco',
            'balde', 'lixeira', 'mop', 'esfregao', 'dispenser',
            'copo descartavel', 'prato descartavel', 'talher descartavel', 'luva descartavel',
            'lenco umedecido', 'fralda descartavel', 'absorvente', 'creme dental', 'escova dental',
        ],
        'exclusoes': [
            'limpeza de terreno', 'limpeza urbana', 'coleta de lixo', 'limpeza e conservacao',
            'limpeza predial', 'limpeza de fossa', 'limpeza de caixa dagua',
            'limpeza de ar condicionado', 'terceirizacao', 'dedetizacao', 'desinsetizacao',
            'prestacao de servico', 'mao de obra', 'alcool combustivel', 'etanol',
            'alcool absoluto', 'detergente enzimatico', 'desinfetante hospitalar de alto nivel',
            'luva cirurgica', 'luva esteril',
        ],
        'gatilhos': [
            'material de limpeza', 'materiais de limpeza', 'produto de limpeza',
            'higiene', 'descartavel', 'detergente', 'desinfetante', 'agua sanitaria',
            'hipoclorito', 'sabao', 'sabonete', 'amaciante', 'alvejante', 'limpa vidro',
            'desengordurante', 'papel higienico', 'papel toalha', 'guardanapo',
            'saco de lixo', 'saco para lixo', 'vassoura', 'rodo', 'esfregao', 'mop',
            'pano de chao', 'esponja', 'balde', 'lixeira', 'copo descartavel',
            'alcool 70', 'alcool gel', 'creme dental', 'escova dental', 'fralda',
        ],
    },
    {
        'id': 'mobiliario_escritorio',
        'tipo': 'material',
        'nome': 'Mobiliário e Equipamentos de Escritório',
        'termos_busca': ['mobiliario', 'moveis de escritorio'],
        'classes': ['7105', '7110', '7125', '7195'],
        'termos_pca': [
            'mobiliario', 'moveis de escritorio', 'cadeira giratoria', 'cadeira ergonomica',
            'cadeira fixa', 'cadeira presidente', 'cadeira diretor', 'cadeira secretaria',
            'cadeira auditorio', 'cadeira plastica', 'mesa de escritorio', 'mesa de reuniao',
            'mesa em l', 'mesa retangular', 'mesa escolar', 'mesa refeitorio',
            'estacao de trabalho', 'gaveteiro', 'armario de aco', 'armario mdf',
            'armario alto', 'armario baixo', 'armario roupeiro', 'arquivo de aco',
            'estante de aco', 'estante biblioteca', 'longarina', 'poltrona', 'sofa',
            'balcao de atendimento', 'carteira escolar', 'conjunto escolar',
            'quadro branco', 'quadro de aviso', 'biombo', 'beliche', 'colchao',
        ],
        'exclusoes': [
            'reforma de mobiliario', 'manutencao de mobiliario', 'locacao de mobiliario',
            'mudanca', 'transporte de moveis', 'prestacao de servico',
            'mesa cirurgica', 'mesa de mayo', 'mesa ginecologica', 'mesa de exame',
            'mesa de som', 'mesa digitalizadora', 'cadeira de rodas', 'cadeira de banho',
            'cadeira odontologica', 'cadeira de coleta', 'cama hospitalar', 'cama fowler',
            'maca', 'berco hospitalar', 'carro de emergencia', 'armario de medicamentos',
            'workstation', 'microcomputador',
        ],
        'gatilhos': [
            'mobiliario', 'moveis', 'movel', 'cadeira', 'mesa de escritorio',
            'mesa de reuniao', 'mesa escolar', 'mesa refeitorio', 'mesa retangular',
            'mesa em l', 'mesa para computador', 'mesa de trabalho', 'armario',
            'arquivo de aco', 'estante', 'longarina', 'poltrona', 'balcao',
            'gaveteiro', 'carteira escolar', 'conjunto escolar', 'quadro branco',
            'sofa', 'roupeiro',
        ],
    },
    {
        'id': 'papelaria_expediente',
        'tipo': 'material',
        'nome': 'Papelaria e Material de Expediente',
        'termos_busca': ['material de expediente'],
        'classes': ['7510', '7520', '7530', '7540'],
        'termos_pca': [
            'material de expediente', 'materiais de expediente', 'papelaria',
            'papel a4', 'papel sulfite', 'papel oficio', 'papel fotografico',
            'papel cartao', 'papel contact', 'papel crepom', 'cartolina',
            'caneta esferografica', 'caneta hidrocor', 'marca texto',
            'marcador para quadro branco', 'pincel atomico', 'lapis', 'lapiseira',
            'grafite', 'borracha escolar', 'apontador', 'giz de cera', 'lapis de cor',
            'cola branca', 'cola bastao', 'tesoura escolar', 'regua', 'corretivo',
            'grampeador', 'grampo', 'extrator de grampo', 'perfurador de papel', 'clipe',
            'pasta suspensa', 'pasta arquivo', 'pasta a-z', 'pasta elastico',
            'pasta catalogo', 'prancheta', 'caixa arquivo', 'envelope', 'caderno',
            'bloco adesivo', 'post it', 'bloco de notas', 'agenda', 'livro ata',
            'etiqueta adesiva', 'fita adesiva', 'fita crepe', 'carimbo',
            'almofada para carimbo', 'bobina termica', 'cracha', 'cordao para cracha',
        ],
        'exclusoes': [
            'servico grafico', 'servicos graficos', 'impressao grafica',
            'outsourcing de impressao', 'locacao de impressora', 'prestacao de servico',
            'almoxarifado virtual', 'papel higienico', 'papel toalha', 'papel aluminio',
            'papel manteiga', 'papel grau cirurgico', 'papel de parede', 'papel filtro',
            'pasta de dente', 'pasta dental', 'pasta termica', 'pasta de amendoim',
            'caneta de insulina', 'caneta alta rotacao', 'caneta baixa rotacao',
            'caneta bisturi', 'grampeador cirurgico', 'grampo cirurgico',
            'envelope cirurgico', 'toner', 'cartucho de tinta',
        ],
        'gatilhos': [
            'expediente', 'papelaria', 'sulfite', 'papel a4', 'papel oficio',
            'papel fotografico', 'cartolina', 'caneta esferografica', 'caneta hidrocor',
            'marca texto', 'marcador quadro', 'lapis', 'lapiseira', 'borracha escolar',
            'apontador', 'grampeador', 'grampo para grampeador', 'clipe', 'clipes',
            'envelope', 'pasta suspensa', 'pasta arquivo', 'pasta elastico',
            'pasta a-z', 'pasta catalogo', 'caixa arquivo', 'caderno',
            'bloco adesivo', 'post-it', 'etiqueta adesiva', 'fita adesiva',
            'fita crepe', 'cola branca', 'cola bastao', 'corretivo',
            'perfurador de papel', 'prancheta', 'carimbo', 'livro ata', 'bobina termica',
        ],
    },
    {
        'id': 'saude_hospitalar',
        'tipo': 'material',
        'nome': 'Materiais Hospitalares, Odontológicos e Laboratoriais',
        'termos_busca': ['material hospitalar', 'insumo laboratorial'],
        'classes': ['6505', '6510', '6515', '6520', '6525', '6530', '6532', '6545', '6640'],
        'termos_pca': [
            'material hospitalar', 'materiais hospitalares', 'insumo hospitalar',
            'luva de procedimento', 'luva cirurgica', 'seringa', 'agulha',
            'gaze', 'atadura', 'esparadrapo', 'curativo', 'compressa', 'micropore',
            'cateter', 'sonda', 'equipo', 'scalp', 'lanceta', 'tira reagente',
            'mascara cirurgica', 'avental descartavel', 'fio de sutura',
            'equipamento hospitalar', 'equipamento medico', 'material odontologico',
            'resina composta', 'anestesico odontologico', 'reagente laboratorial',
            'material de laboratorio', 'tubo de coleta', 'medicamento', 'comprimido',
            'solucao injetavel', 'soro fisiologico', 'insulina', 'vacina',
            'oximetro', 'estetoscopio', 'esfigmomanometro', 'desfibrilador',
            'monitor multiparametro', 'autoclave', 'cama hospitalar', 'maca',
            'cadeira de rodas', 'ressonancia magnetica', 'tomografo',
        ],
        'exclusoes': [
            'plantao medico', 'servicos medicos', 'gestao hospitalar', 'exames laboratoriais',
            'prestacao de servicos de saude', 'manutencao de equipamentos medicos',
            'engenharia clinica', 'locacao de equipamentos', 'coleta de residuos',
            'medicamento veterinario', 'uso veterinario', 'racao', 'vacina animal',
        ],
        'gatilhos': [
            'material hospitalar', 'insumo hospitalar', 'medicamento', 'farmac',
            'comprimido', 'injetavel', 'soro fisiologico', 'seringa', 'agulha',
            'gaze', 'atadura', 'esparadrapo', 'curativo', 'compressa', 'cateter',
            'sonda', 'equipo', 'luva cirurgica', 'luva de procedimento',
            'mascara cirurgica', 'odontologic', 'reagente', 'laboratorial',
            'cirurgic', 'equipamento medico', 'equipamento hospitalar',
            'oximetro', 'estetoscopio', 'esfigmomanometro', 'autoclave',
            'sutura', 'ressonancia magnetica', 'tomografo', 'raio-x', 'raio x',
            'ultrassom',
        ],
    },

    # =========================================================================
    # RAMO 2: SERVIÇOS / OBRAS / MANUTENÇÃO (CATSERV / TERMOS / EXCLUSÕES)
    # =========================================================================
    {
        'id': 'serv_iluminacao_publica',
        'tipo': 'servico',
        'nome': 'Manutenção e Eficiência de Iluminação Pública',
        'termos_busca': ['iluminacao publica'],
        'classes': [],
        'termos_pca': [
            'iluminacao publica', 'manutencao de iluminacao publica',
            'modernizacao de iluminacao publica', 'parque de iluminacao',
            'eficientizacao de iluminacao', 'rede de iluminacao publica',
            'telegestao de iluminacao',
        ],
        'exclusoes': ['aquisicao de lampada', 'compra de material eletrico', 'fornecimento de luminaria'],
        'gatilhos': ['iluminacao publica', 'parque de iluminacao', 'luminaria publica'],
    },
    {
        'id': 'serv_instalacoes_eletricas',
        'tipo': 'servico',
        'nome': 'Instalações Elétricas, Subestações e Energia Solar',
        'termos_busca': ['instalacoes eletricas', 'energia fotovoltaica'],
        'classes': [],
        'termos_pca': [
            'instalacao eletrica', 'instalacoes eletricas', 'manutencao eletrica',
            'subestacao', 'energia fotovoltaica', 'usina fotovoltaica',
            'sistema fotovoltaico', 'eficientizacao energetica', 'spda', 'aterramento',
            'laudo eletrico', 'cabine primaria',
        ],
        'exclusoes': ['veiculo eletrico', 'carro eletrico', 'bisturi eletrico', 'aquisicao de cabo'],
        'gatilhos': ['instalacao eletrica', 'subestacao', 'fotovoltaic', 'energia solar', 'spda'],
    },
    {
        'id': 'serv_climatizacao_pmoc',
        'tipo': 'servico',
        'nome': 'Manutenção de Ar-Condicionado e PMOC',
        'termos_busca': ['manutencao de ar condicionado', 'pmoc'],
        'classes': [],
        'termos_pca': [
            'manutencao de ar condicionado', 'manutencao de climatizacao',
            'pmoc', 'instalacao de ar condicionado', 'higienizacao de ar condicionado',
            'manutencao de refrigeracao', 'chiller', 'vrf', 'limpeza de dutos',
        ],
        'exclusoes': ['compressor de ar comprimido', 'pneu', 'aquisicao de ar condicionado'],
        'gatilhos': ['pmoc', 'manutencao de ar', 'manutencao climatizacao', 'instalacao de ar'],
    },
    {
        'id': 'serv_engenharia_reformas',
        'tipo': 'servico',
        'nome': 'Obras, Engenharia Civil e Reformas Prediais',
        'termos_busca': ['reforma predial', 'obra de engenharia'],
        'classes': [],
        'termos_pca': [
            'reforma predial', 'obra de engenharia', 'execucao de obra',
            'construcao civil', 'pavimentacao', 'drenagem', 'edificacao',
            'projeto de engenharia', 'fiscalizacao de obra', 'impermeabilizacao',
            'recapeamento', 'contencao de encosta',
        ],
        'exclusoes': ['tinta para impressora', 'toner', 'aquisicao de cimento'],
        'gatilhos': ['obra', 'reforma', 'engenharia', 'pavimentacao', 'drenagem', 'fiscalizacao'],
    },
    {
        'id': 'serv_manutencao_predial',
        'tipo': 'servico',
        'nome': 'Manutenção Predial Preventiva e Corretiva',
        'termos_busca': ['manutencao predial'],
        'classes': [],
        'termos_pca': [
            'manutencao predial', 'manutencao preventiva e corretiva',
            'conservacao predial', 'manutencao de instalacoes prediais',
            'manutencao de edificios', 'pequenos reparos prediais',
        ],
        'exclusoes': ['manutencao de veiculos', 'manutencao de frota', 'manutencao de software'],
        'gatilhos': ['manutencao predial', 'conservacao predial', 'instalacoes prediais'],
    },
    {
        'id': 'serv_manutencao_frota',
        'tipo': 'servico',
        'nome': 'Manutenção de Frota e Gestão Veicular',
        'termos_busca': ['manutencao de veiculos', 'manutencao de frota'],
        'classes': [],
        'termos_pca': [
            'manutencao de veiculos', 'manutencao de frota', 'gestao de frota',
            'gerenciamento de frota', 'oficina mecanica', 'alinhamento e balanceamento',
            'funilaria e pintura', 'lavagem de veiculos', 'revisao veicular',
        ],
        'exclusoes': ['aquisicao de veiculo', 'veiculo zero km', 'locacao de veiculo'],
        'gatilhos': ['manutencao de frota', 'manutencao de veiculo', 'gestao de frota', 'oficina'],
    },
    {
        'id': 'serv_limpeza_conservacao',
        'tipo': 'servico',
        'nome': 'Limpeza, Conservação e Terceirização Predial',
        'termos_busca': ['limpeza e conservacao'],
        'classes': [],
        'termos_pca': [
            'limpeza e conservacao', 'limpeza predial', 'asseio e conservacao',
            'limpeza hospitalar', 'terceirizacao de limpeza', 'jardinagem',
            'dedetizacao', 'controle de pragas', 'rocagem', 'poda de arvores',
        ],
        'exclusoes': ['aquisicao de material de limpeza', 'papel higienico', 'detergente'],
        'gatilhos': ['limpeza e conservacao', 'asseio', 'terceirizacao', 'dedetizacao', 'jardinagem'],
    },
    {
        'id': 'serv_ti_software_suporte',
        'tipo': 'servico',
        'nome': 'Serviços de TI, Software e Suporte Técnico',
        'termos_busca': ['desenvolvimento de software', 'suporte tecnico'],
        'classes': [],
        'termos_pca': [
            'desenvolvimento de software', 'fabrica de software', 'sustentacao de sistemas',
            'suporte tecnico de ti', 'service desk', 'help desk', 'locacao de software',
            'licenca de software', 'computacao em nuvem', 'cloud', 'seguranca da informacao',
            'link de internet', 'fibra optica',
        ],
        'exclusoes': ['toner', 'cartucho de tinta', 'mouse', 'teclado'],
        'gatilhos': ['software', 'suporte tecnico', 'service desk', 'cloud', 'nuvem', 'sistemas'],
    },
    {
        'id': 'serv_graficos_impressao',
        'tipo': 'servico',
        'nome': 'Serviços Gráficos, Impressão e Outsourcing',
        'termos_busca': ['servicos graficos', 'outsourcing de impressao'],
        'classes': [],
        'termos_pca': [
            'servico grafico', 'servicos graficos', 'impressao grafica',
            'outsourcing de impressao', 'locacao de impressora', 'reprografia',
            'comunicacao visual', 'banner', 'plotagem', 'encadernacao',
        ],
        'exclusoes': ['papel a4', 'caneta esferografica', 'material de expediente'],
        'gatilhos': [
            'servico grafico', 'grafic', 'outsourcing de impressao',
            'reprografia', 'comunicacao visual',
        ],
    },
    {
        'id': 'serv_saude_gestao_exames',
        'tipo': 'servico',
        'nome': 'Serviços Médicos, Exames e Gestão Hospitalar',
        'termos_busca': ['servicos medicos', 'exames laboratoriais'],
        'classes': [],
        'termos_pca': [
            'servicos medicos', 'plantao medico', 'exames laboratoriais',
            'exames de imagem', 'gestao hospitalar', 'telemedicina',
            'manutencao de equipamentos medicos', 'engenharia clinica',
        ],
        'exclusoes': ['aquisicao de medicamento', 'seringa', 'gaze'],
        'gatilhos': [
            'servicos medicos', 'plantao medico', 'exames',
            'engenharia clinica', 'telemedicina',
        ],
    },
]

_SEGMENTOS_POR_ID = {s['id']: s for s in SEGMENTOS_MERCADO}


def listar_segmentos_padrao():
    """Retorna lista enxuta de segmentos padrão (separados por tipo: material ou servico)."""
    return [
        {
            'id': s['id'],
            'tipo': s.get('tipo', 'material'),
            'nome': s['nome'],
            'termos_busca': list(s['termos_busca']),
            'qtd_classes': len(s['classes']),
            'qtd_termos_pca': len(s['termos_pca']),
            'gatilhos': list(s['gatilhos']),
        }
        for s in SEGMENTOS_MERCADO
    ]


def obter_segmento_padrao(identificador):
    """Localiza um segmento padrão pelo ID (slug) ou pelo nome normalizado."""
    if not identificador:
        return None
    chave = str(identificador).strip()
    if chave in _SEGMENTOS_POR_ID:
        return _SEGMENTOS_POR_ID[chave]
    chave_norm = catalogo.normalizar(chave)
    for seg in SEGMENTOS_MERCADO:
        if catalogo.normalizar(seg['nome']) == chave_norm:
            return seg
    return None


def sugerir_segmentos(termo, limite=4):
    """Sugere segmentos padrão compatíveis com o que o usuário digitou."""
    norm = catalogo.normalizar(termo or '')
    if len(norm) < 2:
        return []
    sugestoes = []
    for seg in SEGMENTOS_MERCADO:
        pontos = 0
        if norm in catalogo.normalizar(seg['nome']):
            pontos += 3
        for g in seg['gatilhos']:
            g_norm = catalogo.normalizar(g)
            if g_norm and (g_norm in norm or norm in g_norm):
                pontos += 2
        if pontos > 0:
            sugestoes.append((pontos, seg))
    sugestoes.sort(key=lambda x: x[0], reverse=True)
    return [
        {
            'id': seg['id'],
            'tipo': seg.get('tipo', 'material'),
            'nome': seg['nome'],
            'termos_busca': list(seg['termos_busca']),
        }
        for _, seg in sugestoes[:limite]
    ]


# ---------------------------------------------------------------------------
# NORMALIZAÇÃO E FILTRAGEM
# ---------------------------------------------------------------------------
def _texto(valor, limite=None):
    if valor is None:
        return None
    texto = html.unescape(str(valor)).strip()
    if not texto:
        return None
    return texto[:limite] if limite else texto


def _normalizar_pdm(valor):
    """Remove sujeiras comuns de cadastro (ex.: ponto final em 'ÓLEO LUBRIFICANTE.')."""
    texto = _texto(valor, 400)
    if not texto:
        return None
    return texto.rstrip(' .;,/-').strip() or None


def _normalizar_categoria(categoria_nome, classificacao_catalogo=None):
    """Normaliza categoria/classificação do catálogo para evitar valores atípicos."""
    cat = _texto(categoria_nome, 120)
    if cat and not re.fullmatch(r'[\d.,]+', cat):
        return cat
    clf = _texto(classificacao_catalogo, 60)
    if clf and not re.fullmatch(r'[\d.,]+', clf):
        return clf
    return None


def _numero_br(valor):
    """Converte número no formato brasileiro (1.234,56 ou 385,2800) ou ISO para float."""
    if valor in (None, '', ' '):
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    txt = str(valor).strip()
    if not txt:
        return None
    if ',' in txt and '.' in txt:
        txt = txt.replace('.', '').replace(',', '.')
    elif ',' in txt:
        txt = txt.replace(',', '.')
    try:
        return float(txt)
    except (TypeError, ValueError):
        return None


def codigos_de_consulta(codigos):
    """Mantida por compatibilidade com o restante do módulo Mercado."""
    vistos = set()
    saida = []
    for codigo in codigos or []:
        tipo = codigo.get('tipo') or 'Material'
        valor = str(codigo.get('classe_codigo') or codigo.get('codigo') or '').strip()
        if not valor:
            continue
        chave = (tipo, valor)
        if chave not in vistos:
            vistos.add(chave)
            saida.append(chave)
    return saida[:6]


def _token_casa(token, token_rad, palavra):
    """Compara token/radical com uma palavra normalizada do texto."""
    if not palavra:
        return False
    if token == palavra or token_rad == palavra:
        return True
    if len(token_rad) >= 4 and palavra.startswith(token_rad):
        return True
    if len(palavra) >= 4 and token_rad.startswith(palavra):
        return True
    return False


def _montar_grupos_tokens(lista_termos):
    grupos = []
    vistos = set()
    for parte in lista_termos or []:
        tokens = catalogo.tokenizar(parte or '')
        if not tokens:
            continue
        chave = tuple(tokens)
        if chave in vistos:
            continue
        vistos.add(chave)
        grupos.append([(t, catalogo.radical(t)) for t in tokens])
    return grupos


def _preparar_criterios_busca(termo, codigos=None, filtros=None):
    """
    Prepara os critérios de 2 camadas para varredura local do PCA:
    - classes_alvo: conjunto de códigos de Classificação Superior (4 dígitos)
    - grupos_termos: grupos de tokens (cada grupo exige 100% dos seus tokens)
    - exclusoes_norm: frases normalizadas que descartam falsos positivos
    """
    filtros = filtros or {}
    seg = obter_segmento_padrao(filtros.get('segmento_padrao') or filtros.get('segmento_nome'))

    classes_alvo = set()
    termos_finais = []
    exclusoes_norm = []

    if seg:
        classes_alvo.update(str(c).strip() for c in seg.get('classes') or [] if str(c).strip())
        termos_finais.extend(seg.get('termos_pca') or [])
        exclusoes_norm.extend(
            catalogo.normalizar(ex) for ex in (seg.get('exclusoes') or []) if catalogo.normalizar(ex)
        )

    # Soma termos digitados pelo usuário (separados por vírgula)
    for parte in catalogo.dividir_termos(termo or ''):
        termos_finais.append(parte)

    # Soma classes vindas de códigos CATMAT/CATSERV resolvidos (se existirem)
    for codigo in (codigos or [])[:12]:
        cls_cod = str(codigo.get('classe_codigo') or '').strip()
        if cls_cod and cls_cod.isdigit() and len(cls_cod) == 4:
            classes_alvo.add(cls_cod)

    grupos_termos = _montar_grupos_tokens(termos_finais)
    return classes_alvo, grupos_termos, exclusoes_norm


def _casa_item_pca(texto_bruto, codigo_classificacao, classes_alvo, grupos_termos, exclusoes_norm):
    """
    Aplica a filtragem em 2 camadas:
    1) Descarta se bater em alguma exclusão do segmento.
    2) Aceita se o Código da Classificação Superior estiver nas classes do segmento.
    3) Aceita se o texto (sem coluna Categoria) casar 100% dos tokens de algum termo.
    """
    texto_norm = catalogo.normalizar(texto_bruto or '')
    if exclusoes_norm and texto_norm:
        for ex in exclusoes_norm:
            if ex in texto_norm:
                return False

    cod_limpo = re.sub(r'\D', '', str(codigo_classificacao or ''))
    if classes_alvo and cod_limpo:
        if cod_limpo in classes_alvo or (len(cod_limpo) >= 4 and cod_limpo[:4] in classes_alvo):
            return True

    if not grupos_termos:
        return not classes_alvo

    if not texto_norm:
        return False

    palavras = set(texto_norm.split(' '))
    for grupo in grupos_termos:
        if not grupo:
            continue
        if all(
            any(_token_casa(token, token_rad, palavra) for palavra in palavras)
            for token, token_rad in grupo
        ):
            return True
    return False


def _metadados_do_arquivo(nome_arquivo):
    """
    Extrai (uf, cnpj, orgao) do nome da planilha:
    - Padrão baixar_pca.py: 'BR - 10727655000110 - ORGAO - 2027.csv'
    - Padrão manual PNCP: 'PLANILHA PCA - 88814199000132 - MUNICIPIO ... - 2027.csv'
    """
    base = os.path.splitext(os.path.basename(nome_arquivo))[0]
    partes = [p.strip() for p in base.split(' - ') if p.strip()]
    uf = None
    cnpj = None
    orgao = None

    m_cnpj = re.search(r'(\d{14})', base)
    if m_cnpj:
        cnpj = m_cnpj.group(1)

    if len(partes) >= 4 and len(partes[0]) == 2 and partes[0].isalpha():
        uf = partes[0].upper() if partes[0].upper() != 'BR' else None
        orgao = ' - '.join(partes[2:-1]).strip() or None
    elif len(partes) >= 3:
        candidatos = [
            p for p in partes
            if p.upper() != 'PLANILHA PCA'
            and not re.fullmatch(r'\d{14}', p)
            and not re.fullmatch(r'20\d{2}', p)
        ]
        if candidatos:
            orgao = ' - '.join(candidatos).strip()

    return uf, cnpj, orgao


def _mapear_colunas(cabecalho):
    """Mapeia os índices das colunas oficiais do CSV do PCA (tolerante a acentos/BOM)."""
    mapa = {}
    for idx, col in enumerate(cabecalho):
        norm = catalogo.normalizar(col.lstrip('\ufeff'))
        if 'unidade responsavel' in norm:
            mapa['unidade'] = idx
        elif norm == 'uasg':
            mapa['uasg'] = idx
        elif 'id do item no pca' in norm:
            mapa['numero_item'] = idx
        elif 'categoria do item' in norm:
            mapa['categoria'] = idx
        elif 'nome da futura contratacao' in norm:
            mapa['nome_futura'] = idx
        elif 'classificacao do catalogo' in norm:
            mapa['classificacao_catalogo'] = idx
        elif 'codigo da classificacao superior' in norm:
            mapa['cod_classificacao'] = idx
        elif 'nome da classificacao superior' in norm:
            mapa['nome_classificacao'] = idx
        elif 'nome do pdm' in norm:
            mapa['pdm_nome'] = idx
        elif 'codigo do item' in norm:
            mapa['codigo_item'] = idx
        elif 'descricao do item' in norm:
            mapa['descricao'] = idx
        elif 'unidade de fornecimento' in norm:
            mapa['unidade_fornecimento'] = idx
        elif 'quantidade estimada' in norm:
            mapa['quantidade'] = idx
        elif 'valor unitario' in norm:
            mapa['valor_unitario'] = idx
        elif 'valor total estimado' in norm:
            mapa['valor_total'] = idx
        elif 'data desejada' in norm:
            mapa['data_desejada'] = idx
    return mapa


def _celula(row, mapa, chave):
    idx = mapa.get(chave)
    if idx is None or idx >= len(row):
        return None
    return row[idx]


def _ler_csv_pca(caminho, ano_pca, classes_alvo, grupos_termos, exclusoes_norm,
                 limite_itens, ufs_set=None, tipo_alvo=None):
    """Lê uma planilha CSV do PCA e devolve somente os itens relevantes para a pesquisa."""
    uf_arq, cnpj_arq, orgao_arq = _metadados_do_arquivo(caminho)
    if ufs_set and uf_arq and uf_arq not in ufs_set:
        return []

    itens = []
    for enc in ('utf-8-sig', 'latin-1'):
        try:
            with open(caminho, 'r', encoding=enc, newline='', errors='replace') as f:
                primeira = f.readline()
                if not primeira:
                    return []
                delimitador = ';' if primeira.count(';') >= primeira.count(',') else ','
                f.seek(0)
                leitor = csv.reader(f, delimiter=delimitador)
                cabecalho = next(leitor, None)
                if not cabecalho:
                    return []
                mapa = _mapear_colunas(cabecalho)
                if not mapa:
                    return []

                for linha_idx, row in enumerate(leitor, start=1):
                    if not row:
                        continue

                    cod_classificacao = _texto(_celula(row, mapa, 'cod_classificacao'))
                    nome_classificacao = _texto(_celula(row, mapa, 'nome_classificacao'), 400)
                    nome_futura = _texto(_celula(row, mapa, 'nome_futura'), 400)
                    pdm_nome = _normalizar_pdm(_celula(row, mapa, 'pdm_nome'))
                    desc_item = _texto(_celula(row, mapa, 'descricao'), 800)

                    if tipo_alvo in ('material', 'servico'):
                        clf_cat_norm = catalogo.normalizar(_celula(row, mapa, 'classificacao_catalogo') or '')
                        if tipo_alvo == 'material' and 'servic' in clf_cat_norm:
                            continue
                        if tipo_alvo == 'servico' and 'materi' in clf_cat_norm:
                            continue

                    # ATENÇÃO: 'categoria' NÃO entra aqui para não gerar falsos positivos com a palavra "Material"
                    texto_busca = ' '.join(filter(None, [
                        nome_classificacao,
                        nome_futura,
                        pdm_nome,
                        desc_item,
                    ]))
                    if not _casa_item_pca(
                        texto_busca, cod_classificacao, classes_alvo, grupos_termos, exclusoes_norm
                    ):
                        continue

                    categoria = _normalizar_categoria(
                        _celula(row, mapa, 'categoria'),
                        _celula(row, mapa, 'classificacao_catalogo'),
                    )
                    valor_total = _numero_br(_celula(row, mapa, 'valor_total'))
                    quantidade = _numero_br(_celula(row, mapa, 'quantidade'))
                    valor_unitario = _numero_br(_celula(row, mapa, 'valor_unitario'))
                    unidade = _texto(_celula(row, mapa, 'unidade'), 300)
                    orgao = orgao_arq or unidade or 'Órgão não informado'

                    descricao_final = desc_item or pdm_nome or nome_futura or nome_classificacao
                    if nome_futura and desc_item and nome_futura.lower() not in desc_item.lower():
                        descricao_final = ('%s — %s' % (nome_futura, desc_item))[:800]

                    num_item_raw = _texto(_celula(row, mapa, 'numero_item'))
                    try:
                        numero_item = int(num_item_raw) if num_item_raw else linha_idx
                    except (TypeError, ValueError):
                        numero_item = linha_idx

                    itens.append({
                        'ano_pca': ano_pca,
                        'orgao': orgao,
                        'cnpj_orgao': cnpj_arq,
                        'unidade': unidade,
                        'codigo_classificacao': cod_classificacao,
                        'nome_classificacao': nome_classificacao,
                        'nome_futura_contratacao': nome_futura,
                        'pdm_nome': pdm_nome,
                        'categoria': categoria,
                        'descricao': descricao_final,
                        'quantidade': quantidade,
                        'unidade_fornecimento': _texto(_celula(row, mapa, 'unidade_fornecimento')),
                        'valor_total': round(valor_total, 2) if valor_total is not None else None,
                        'valor_unitario': valor_unitario,
                        'data_desejada': _texto(_celula(row, mapa, 'data_desejada')),
                        'numero_item': numero_item,
                        'id_pca': '%s-0-%s' % (cnpj_arq or 'LOCAL', ano_pca),
                        'codigo_item': _texto(_celula(row, mapa, 'codigo_item')),
                    })
                    if len(itens) >= limite_itens:
                        break
            break
        except UnicodeDecodeError:
            continue
        except Exception as exc:  # noqa: BLE001
            logger.warning('Falha ao ler CSV PCA %s: %s', os.path.basename(caminho), exc)
            return []

    return itens


def coletar(ano_pca, codigos, termo=None, cancelado=None, segundos_limite=None,
            ao_progresso=None, filtros=None):
    """
    Coleta os itens de PCA do ano-alvo lendo diretamente as planilhas CSV locais
    em pca/<ano_pca>/, aplicando busca em 2 camadas (Classes CATMAT + Termos).

    Retorna {'itens', 'resumo', 'avisos', 'erros', 'consultado', 'ano_pca'}.
    """
    segundos_limite = segundos_limite or getattr(cfg, 'SEG_PCA', 60)
    limite_tempo = time.monotonic() + segundos_limite
    max_registros = getattr(cfg, 'MAX_REGISTROS_PCA', 4000)

    pasta_ano = os.path.join(PASTA_PCA_RAIZ, str(ano_pca))
    classes_alvo, grupos_termos, exclusoes_norm = _preparar_criterios_busca(termo, codigos, filtros)
    seg_ativo = obter_segmento_padrao(
        (filtros or {}).get('segmento_padrao') or (filtros or {}).get('segmento_nome')
    )
    nat_filtro = ((filtros or {}).get('natureza') or '').strip().lower()
    tipo_alvo = nat_filtro if nat_filtro in ('material', 'servico') else (
        seg_ativo.get('tipo') if seg_ativo else None
    )
    ufs_filtro = (filtros or {}).get('ufs') or []
    ufs_set = {u.upper() for u in ufs_filtro if u}

    itens, avisos, erros = [], [], []
    vistos = set()

    if not os.path.isdir(pasta_ano):
        avisos.append(
            'Pasta local pca/%d não encontrada. Execute "python baixar_pca.py %d" para baixar as planilhas.'
            % (ano_pca, ano_pca)
        )
        return {
            'itens': [],
            'resumo': resumir([], ano_pca),
            'avisos': avisos,
            'erros': [],
            'consultado': 0,
            'ano_pca': ano_pca,
        }

    arquivos = sorted(
        f for f in os.listdir(pasta_ano)
        if f.lower().endswith('.csv') and not f.lower().endswith('.tmp')
    )
    if not arquivos:
        avisos.append(
            'Nenhuma planilha CSV encontrada em pca/%d. Execute "python baixar_pca.py %d".'
            % (ano_pca, ano_pca)
        )
        return {
            'itens': [],
            'resumo': resumir([], ano_pca),
            'avisos': avisos,
            'erros': [],
            'consultado': 0,
            'ano_pca': ano_pca,
        }

    if ao_progresso:
        ao_progresso({'mensagem': 'Lendo %d planilha(s) locais do PCA %d...' % (len(arquivos), ano_pca)})

    arquivos_lidos = 0
    for nome_arq in arquivos:
        if cancelado is not None and cancelado.is_set():
            break
        if time.monotonic() > limite_tempo:
            avisos.append(
                'Leitura local do PCA %d atingiu o limite de %ds (%d/%d planilhas lidas).'
                % (ano_pca, segundos_limite, arquivos_lidos, len(arquivos))
            )
            break
        if len(itens) >= max_registros:
            break

        caminho = os.path.join(pasta_ano, nome_arq)
        restante = max_registros - len(itens)
        lote = _ler_csv_pca(
            caminho, ano_pca, classes_alvo, grupos_termos, exclusoes_norm,
            restante, ufs_set=ufs_set, tipo_alvo=tipo_alvo
        )
        arquivos_lidos += 1

        for item in lote:
            chave = (item['ano_pca'], item['cnpj_orgao'], item['numero_item'], item['codigo_item'], item['descricao'])
            if chave in vistos:
                continue
            vistos.add(chave)
            itens.append(item)

    resumo = resumir(itens, ano_pca)
    if not itens:
        avisos.append(
            'Nenhum item planejado para "%s" encontrado nas %d planilha(s) locais do PCA %d.'
            % (termo or 'segmento', arquivos_lidos, ano_pca)
        )

    return {
        'itens': itens,
        'resumo': resumo,
        'avisos': avisos,
        'erros': erros[:8],
        'consultado': arquivos_lidos,
        'ano_pca': ano_pca,
    }


def filtrar_por_ano(itens, ano_pca):
    """Separa os itens de PCA de um exercício específico (ex.: 2026 vs. 2027)."""
    if ano_pca is None:
        return list(itens or [])
    return [i for i in (itens or []) if i.get('ano_pca') == ano_pca]


def resumir(itens, ano_pca=None):
    """Totais do PCA para os KPIs da interface (filtrado por ano_pca se informado)."""
    base = filtrar_por_ano(itens, ano_pca) if ano_pca is not None else list(itens or [])
    valor = sum(item.get('valor_total') or 0 for item in base)
    quantidade = sum(item.get('quantidade') or 0 for item in base)
    orgaos = {item.get('cnpj_orgao') or item.get('orgao') for item in base if item.get('orgao')}
    unidades = {item.get('unidade') for item in base if item.get('unidade')}

    por_orgao = {}
    for item in base:
        chave = item.get('cnpj_orgao') or item.get('orgao') or 'Não informado'
        registro = por_orgao.setdefault(chave, {
            'nome': item.get('orgao') or 'Órgão não informado',
            'valor': 0.0,
            'itens': 0,
            'quantidade': 0.0,
        })
        registro['valor'] += item.get('valor_total') or 0
        registro['quantidade'] += item.get('quantidade') or 0
        registro['itens'] += 1
    orgaos_ordenados = sorted(por_orgao.items(), key=lambda x: x[1]['valor'], reverse=True)

    return {
        'ano_pca': ano_pca,
        'itens': len(base),
        'valor_total': round(valor, 2),
        'quantidade_total': round(quantidade, 2),
        'orgaos': len(orgaos),
        'unidades': len(unidades),
        'por_orgao': [
            {'chave': chave, **dados, 'valor': round(dados['valor'], 2)}
            for chave, dados in orgaos_ordenados[:15]
        ],
        # Regra de ouro: nunca usar data_desejada do PCA para curva mensal
        'por_mes': [],
    }


def cruzar_planejado_realizado(itens_pca, registros_ano_vigente, limite=15, ano_pca=None):
    """
    Compara, por órgão, o que está planejado no PCA do ano vigente com o que
    já foi contratado/homologado no mesmo exercício.
    """
    base_pca = filtrar_por_ano(itens_pca, ano_pca) if ano_pca is not None else list(itens_pca or [])
    por_orgao = {}
    for item in base_pca:
        chave = item.get('cnpj_orgao') or item.get('orgao') or 'Não informado'
        registro = por_orgao.setdefault(chave, {
            'orgao': item.get('orgao') or 'Órgão não informado',
            'planejado': 0.0,
            'contratado': 0.0,
            'itens_plano': 0,
        })
        registro['planejado'] += item.get('valor_total') or 0
        registro['itens_plano'] += 1

    for registro in registros_ano_vigente:
        chave = registro.get('cnpj_orgao') or registro.get('orgao') or 'Não informado'
        alvo = por_orgao.get(chave)
        if alvo is None:
            alvo = por_orgao.setdefault(chave, {
                'orgao': registro.get('orgao') or 'Órgão não informado',
                'planejado': 0.0,
                'contratado': 0.0,
                'itens_plano': 0,
            })
        alvo['contratado'] += registro.get('valor_total') or 0

    saida = []
    for chave, dados in por_orgao.items():
        planejado = dados['planejado']
        contratado = dados['contratado']
        saida.append({
            'chave': str(chave),
            'orgao': dados['orgao'],
            'planejado': round(planejado, 2),
            'contratado': round(contratado, 2),
            'saldo': round(planejado - contratado, 2),
            'execucao_pct': round(contratado / planejado * 100, 2) if planejado > 0 else None,
            'itens_plano': dados['itens_plano'],
        })
    saida.sort(key=lambda x: x['planejado'], reverse=True)
    return saida[:limite]