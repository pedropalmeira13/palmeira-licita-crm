import sqlite3
import requests
import os

DB_PATH = os.path.join('instance', 'banco.db') 
if not os.path.exists(DB_PATH):
    DB_PATH = 'banco.db'

def configurar_banco():
    conn = sqlite3.connect(DB_PATH)
    conn.execute('''
        CREATE TABLE IF NOT EXISTS catalogo_governo (
            codigo TEXT PRIMARY KEY,
            descricao TEXT,
            tipo TEXT
        )
    ''')
    conn.commit()
    return conn

def importar_dados():
    conn = configurar_banco()
    cursor = conn.cursor()
    
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'application/json'
    }

    print("Baixando CATSER (Serviços) com HTTPS...")
    try:
        res_servicos = requests.get("https://compras.dados.gov.br/servicos/v1/servicos.json?tamanho=500", headers=headers, timeout=15)
        if res_servicos.status_code == 200:
            for item in res_servicos.json().get('_embedded', {}).get('servicos', []):
                cursor.execute("INSERT OR IGNORE INTO catalogo_governo (codigo, descricao, tipo) VALUES (?, ?, ?)",
                               (str(item['codigo']), item['descricao'].strip(), 'Serviço'))
        else:
            print(f"Bloqueio da API. Status: {res_servicos.status_code}")
    except Exception as e:
        print(f"Erro CATSER: {e}")

    print("Baixando CATMAT (Materiais) com HTTPS...")
    try:
        res_mat = requests.get("https://compras.dados.gov.br/materiais/v1/classes.json?tamanho=500", headers=headers, timeout=15)
        if res_mat.status_code == 200:
            for item in res_mat.json().get('_embedded', {}).get('classes', []):
                cursor.execute("INSERT OR IGNORE INTO catalogo_governo (codigo, descricao, tipo) VALUES (?, ?, ?)",
                               (str(item['codigo']), item['descricao'].strip(), 'Material'))
        else:
            print(f"Bloqueio da API. Status: {res_mat.status_code}")
    except Exception as e:
        print(f"Erro CATMAT: {e}")

    # ==============================================================
    # CATÁLOGO EXPANDIDO DE SEGURANÇA (Bombas, Compressores e Manutenção)
    # ==============================================================
    print("Injetando catálogo expandido de segurança...")
    termos_essenciais = [
        # Bombas e Compressores
        ("EXP01", "Manutenção de Compressores", "Serviço"),
        ("EXP02", "Manutenção de Bombas e Moto-Bombas", "Serviço"),
        ("EXP03", "Bombas e Compressores", "Material"),
        ("EXP04", "Manutenção de Bombas Hidráulicas", "Serviço"),
        ("EXP05", "Instalação e Manutenção de Compressores", "Serviço"),
        ("EXP06", "Manutenção de Equipamentos Pneumáticos", "Serviço"),
        ("EXP07", "Manutenção Bomba Combustível", "Serviço"),
        
        # Válvulas, Tubos e Conexões
        ("EXP08", "Válvulas e Atuadores", "Material"),
        ("EXP09", "Manutenção de Válvulas e Atuadores", "Serviço"),
        ("EXP10", "Canos, Tubos, Mangueiras e Acessórios", "Material"),
        ("EXP11", "Equipamento de Instalações Hidráulicas e de Aquecimento", "Material"),
        ("EXP12", "Manutenção de Sistemas de Tubulações Industriais e Caldeiraria", "Serviço"),
        
        # Manutenção Industrial e Mecânica
        ("EXP13", "Manutenção Industrial", "Serviço"),
        ("EXP14", "Manutenção e Reparo de Produtos Fabricados de Metal, Maquinaria e Equipamentos", "Serviço"),
        ("EXP15", "Equipamentos de Transmissão de Força Mecânica", "Material"),
        ("EXP16", "Rolamentos e Mancais", "Material"),
        ("EXP17", "Motores, Turbinas e seus Componentes", "Material"),
        ("EXP18", "Manutenção de Motores Elétricos", "Serviço"),
        ("EXP19", "Manutenção de Redutores de Velocidade", "Serviço"),
        ("EXP20", "Manutenção de Equipamentos Hidromecânicos", "Serviço"),
        
        # Elétrica e Energia
        ("EXP21", "Material Elétrico", "Material"),
        ("EXP22", "Instalação Elétrica", "Serviço"),
        ("EXP23", "Condutores Elétricos e Equipamentos para Geração e Distribuição de Energia", "Material"),
        ("EXP24", "Componentes de Equipamentos Elétricos e Eletrônicos", "Material"),
        
        # Ferramentas e Oficina
        ("EXP25", "Ferramentas Manuais", "Material"),
        ("EXP26", "Equipamentos para Oficinas de Manutenção e Reparos", "Material"),
        ("EXP27", "Instrumentos de Medição", "Material")
    ]
    
    for codigo, desc, tipo in termos_essenciais:
        cursor.execute("INSERT OR IGNORE INTO catalogo_governo (codigo, descricao, tipo) VALUES (?, ?, ?)", (codigo, desc, tipo))
    
    conn.commit()
    conn.close()
    print("Catálogo Oficial expandido importado e configurado com sucesso!")

if __name__ == '__main__':
    importar_dados()