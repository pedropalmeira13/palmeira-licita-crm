# -*- coding: utf-8 -*-
"""
Ponte de Integração Site Institucional -> CRM Palmeira Licita (Organização Matriz).

Endpoint autenticado:
    POST /api/site/leads
    Header obrigatório: X-Site-Token: <CRM_SITE_API_TOKEN>
"""

import os
import re
import secrets

from flask import Blueprint, current_app, jsonify, request

from database import get_db

site_integracao_bp = Blueprint("site_integracao", __name__)


def _limpar_cnpj(valor):
    return re.sub(r"\D", "", str(valor or ""))


def _obter_token_esperado():
    return (
        os.environ.get("CRM_SITE_API_TOKEN")
        or current_app.config.get("CRM_SITE_API_TOKEN")
        or ""
    ).strip()


def _colunas_tabela(db, tabela):
    try:
        rows = db.execute(f"PRAGMA table_info({tabela})").fetchall()
        return {r[1] for r in rows}
    except Exception:
        return set()


def _montar_resumo_historico(dados):
    origem = (dados.get("origem") or "site").strip()
    partes = [f"Lead capturado pelo Site Institucional (origem: {origem})."]
    if dados.get("termo_pesquisado"):
        uf_p = dados.get("uf_pesquisada") or "BR"
        partes.append(f"Pesquisou no Buscador PNCP: \"{dados['termo_pesquisado']}\" ({uf_p}).")
    if dados.get("plano_interesse"):
        partes.append(f"Plano de interesse: {dados['plano_interesse']}.")
    if dados.get("pontuacao_diagnostico") is not None:
        partes.append(f"Teste de Prontidão: {dados['pontuacao_diagnostico']}/100.")
    if dados.get("porte"):
        partes.append(f"Porte: {dados['porte']}.")
    if dados.get("cnae_principal"):
        partes.append(f"CNAE Principal: {dados['cnae_principal']}.")
    if dados.get("mensagem"):
        partes.append(f"Mensagem: {dados['mensagem']}")
    return " ".join(partes)


@site_integracao_bp.route("/api/site/leads", methods=["POST"])
def receber_lead_site():
    token_esperado = _obter_token_esperado()
    token_recebido = (request.headers.get("X-Site-Token") or "").strip()

    if not token_esperado:
        return jsonify({
            "ok": False,
            "erro": "CRM_SITE_API_TOKEN não configurado no ambiente do CRM.",
        }), 503

    if not token_recebido or not secrets.compare_digest(token_recebido, token_esperado):
        return jsonify({"ok": False, "erro": "Token de integração inválido."}), 403

    dados = request.get_json(silent=True) or {}
    nome = (dados.get("nome") or "").strip()
    if len(nome) < 2:
        return jsonify({"ok": False, "erro": "Campo 'nome' é obrigatório."}), 400

    empresa = (dados.get("empresa") or "").strip()
    cnpj = _limpar_cnpj(dados.get("cnpj"))
    whatsapp = (dados.get("whatsapp") or "").strip()
    email = (dados.get("email") or "").strip().lower()
    uf = (dados.get("uf") or dados.get("uf_pesquisada") or "").strip().upper()[:2]
    termo = (dados.get("termo_pesquisado") or "").strip()
    plano_raw = (dados.get("plano_interesse") or "").strip()
    plano = plano_raw if plano_raw in ("Essencial", "Pro", "Prime") else "Essencial"

    db = get_db()
    cols_clientes = _colunas_tabela(db, "clientes")
    if not cols_clientes:
        return jsonify({"ok": False, "erro": "Tabela 'clientes' não localizada no CRM."}), 500

    # Verifica se já existe cliente com o mesmo CNPJ para não duplicar
    cliente_existente = None
    if len(cnpj) == 14 and "cnpj" in cols_clientes:
        cliente_existente = db.execute(
            "SELECT id FROM clientes WHERE REPLACE(REPLACE(REPLACE(cnpj, '.', ''), '/', ''), '-', '') = ? LIMIT 1",
            (cnpj,),
        ).fetchone()

    duplicado = False
    if cliente_existente:
        cliente_id = cliente_existente["id"]
        duplicado = True
    else:
        mapa_valores = {
            "nome": nome,
            "empresa": empresa or nome,
            "cnpj": cnpj,
            "telefone": whatsapp,
            "whatsapp": whatsapp,
            "email": email,
            "uf": uf,
            "regioes_interesse": uf,
            "raio_prioritario": uf,
            "palavras_chave": termo,
            "plano": plano,
            "status_kanban": "Prospecção",
            "origem": f"Site ({dados.get('origem') or 'buscador'})",
            "observacoes": _montar_resumo_historico(dados),
        }

        colunas_insert = []
        valores_insert = []
        for col, val in mapa_valores.items():
            if col in cols_clientes:
                colunas_insert.append(col)
                valores_insert.append(val)

        placeholders = ", ".join(["?"] * len(colunas_insert))
        sql_insert = f"INSERT INTO clientes ({', '.join(colunas_insert)}) VALUES ({placeholders})"
        cur = db.execute(sql_insert, tuple(valores_insert))
        cliente_id = cur.lastrowid

    # Registra no histórico do cliente (se a tabela existir)
    cols_hist = _colunas_tabela(db, "historico")
    if {"cliente_id", "tipo", "descricao"}.issubset(cols_hist):
        db.execute(
            "INSERT INTO historico (cliente_id, tipo, descricao) VALUES (?, ?, ?)",
            (cliente_id, "Lead Site Institucional", _montar_resumo_historico(dados)),
        )

    db.commit()

    return jsonify({
        "ok": True,
        "cliente_id": cliente_id,
        "duplicado": duplicado,
        "mensagem": "Lead registrado na Organização Matriz do CRM.",
    }), (200 if duplicado else 201)