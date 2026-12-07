# -*- coding: utf-8 -*-
"""Teste de sincronização entre o espelho JSON e o banco SQLite.

Fluxo coberto (pontos de escrita reais da aplicação):

1. cadastro e login de um usuário descartável;
2. criação de tópico          -> POST /api/topics
3. nota no tópico             -> POST /topic/<t>/notes
4. sessão de respostas        -> POST /save_answers
5. exclusão do tópico         -> POST /topic/<t>/delete

Após cada escrita, o espelho ``data/users/<usuario>/topics/<t>.json`` é
comparado com ``TopicModel._carregar_topico`` (SQLite, fonte da verdade),
usando a própria definição de divergência do código
(``_espelho_divergente``) e uma comparação profunda normalizando as chaves
padrão. Ao final, usuário, tópico e espelho são removidos.

Os arquivos do teste ficam em um diretório temporário (``BASE_DIR`` é
redirecionado após o startup), então os dados reais não são tocados; apenas
a linha do usuário descartável é criada e apagada no banco.

Execução (a partir de ``backend/``):

    python -X utf8 test_espelho.py
"""
import json
import os
import shutil
import sys
import tempfile

BACKEND = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BACKEND)
os.chdir(BACKEND)

import app as app_modulo  # noqa: E402  (executa o startup: backfill idempotente)
from models.user_model import db, User  # noqa: E402
from models.topic_model import TopicModel, _espelho_divergente  # noqa: E402

PADRAO = {
    'items': [],
    'notes': [],
    'study_strategy': None,
    'generated_questions_sessions': [],
}

NOME_USUARIO = 'Espelho Teste'
EMAIL = 'espelho.teste@example.com'
SENHA = 'senha_de_teste_123'
TOPICO_ESPERADO = 'Teste_Espelho'

falhas = []


def normalizar(dados):
    completo = dict(PADRAO)
    completo.update(dados or {})
    return completo


def conferir(etapa, comparar_bruto):
    """Compara o espelho com o banco e registra o resultado da etapa."""
    with app_modulo.app.app_context():
        usuario = User.query.filter_by(email=EMAIL).first()
        if usuario is None:
            falhas.append(f'{etapa}: usuário descartável não encontrado.')
            return
        caminho = TopicModel.get_json_path(usuario, TOPICO_ESPERADO)
        dados_banco = TopicModel._carregar_topico(usuario, TOPICO_ESPERADO)

    if caminho is None or not os.path.exists(caminho):
        falhas.append(f'{etapa}: espelho JSON não existe em {caminho}.')
        return

    with open(caminho, 'r', encoding='utf-8') as arquivo:
        dados_espelho = json.load(arquivo)
    if isinstance(dados_espelho, list):
        dados_espelho = {'items': dados_espelho}

    divergente = _espelho_divergente(caminho, dados_banco)
    profundo_ok = normalizar(dados_espelho) == normalizar(dados_banco)
    bruto_ok = dados_espelho == dados_banco

    status = 'OK'
    if divergente or not profundo_ok:
        status = 'FALHOU'
        falhas.append(
            f'{etapa}: espelho divergente={divergente} '
            f'comparacao_profunda_ok={profundo_ok}'
        )
        if not profundo_ok:
            chaves = set(normalizar(dados_espelho)) | set(normalizar(dados_banco))
            dif = sorted(
                k for k in chaves
                if normalizar(dados_espelho).get(k)
                != normalizar(dados_banco).get(k)
            )
            falhas.append(f'{etapa}: chaves divergentes: {dif}')
    print(
        f'[{status}] {etapa}: espelho x banco | '
        f'_espelho_divergente={divergente} | '
        f'profundo_ok={profundo_ok} | bruto_identico={bruto_ok}'
    )


def principal():
    pasta_tmp = tempfile.mkdtemp(prefix='espelho_teste_')
    app_modulo.app.config['BASE_DIR'] = pasta_tmp
    cliente = app_modulo.app.test_client()

    try:
        # 1. cadastro e login do usuário descartável
        resp = cliente.post('/auth/register', json={
            'username': NOME_USUARIO,
            'email': EMAIL,
            'password': SENHA,
        })
        if resp.status_code != 200 or not resp.get_json().get('success'):
            falhas.append(f'registro: HTTP {resp.status_code} {resp.get_json()}')
            print('[FALHOU] registro de usuário descartável')
            return 1
        print(f'[OK] registro: HTTP {resp.status_code}')

        resp = cliente.post('/auth/login', json={'email': EMAIL, 'password': SENHA})
        if resp.status_code != 200 or not resp.get_json().get('success'):
            falhas.append(f'login: HTTP {resp.status_code} {resp.get_json()}')
            print('[FALHOU] login')
            return 1
        print(f'[OK] login: HTTP {resp.status_code}')

        # 2. criação do tópico
        resp = cliente.post('/api/topics', data={'nome': TOPICO_ESPERADO})
        corpo = resp.get_json() or {}
        if resp.status_code != 200 or not corpo.get('success'):
            falhas.append(f'criar tópico: HTTP {resp.status_code} {corpo}')
            print('[FALHOU] criação do tópico')
            return 1
        # Na criação o espelho nasce com {"items": []}; a comparação profunda
        # normaliza as chaves padrão (mesmo critério de _espelho_divergente).
        conferir('apos criar topico', comparar_bruto=False)

        # 3. nota no tópico (add_note grava no banco e espelha)
        resp = cliente.post(
            f'/topic/{TOPICO_ESPERADO}/notes',
            json={'text': 'nota escrita pelo teste de espelho'},
        )
        if resp.status_code != 201:
            falhas.append(f'nota: HTTP {resp.status_code} {resp.get_json()}')
            print('[FALHOU] escrita de nota')
        else:
            print(f'[OK] nota: HTTP {resp.status_code}')
        conferir('apos adicionar nota', comparar_bruto=True)

        # 4. sessão de respostas (save_answers grava no banco e espelha)
        resp = cliente.post('/save_answers', json={
            'topic': TOPICO_ESPERADO,
            'session_data': {
                'modelo': 'gemma4:cloud',
                'respostas': [{'questao': 'teste', 'resposta': 'A'}],
            },
        })
        if resp.status_code != 200 or not (resp.get_json() or {}).get('success'):
            falhas.append(f'save_answers: HTTP {resp.status_code} {resp.get_json()}')
            print('[FALHOU] save_answers')
        else:
            print(f'[OK] save_answers: HTTP {resp.status_code}')
        conferir('apos save_answers', comparar_bruto=True)

        # 5. exclusão do tópico não pode deixar espelho órfão
        resp = cliente.post(f'/topic/{TOPICO_ESPERADO}/delete')
        with app_modulo.app.app_context():
            usuario = User.query.filter_by(email=EMAIL).first()
            caminho = TopicModel.get_json_path(usuario, TOPICO_ESPERADO)
            linha_existe = TopicModel._linha_topico(usuario, TOPICO_ESPERADO)
        espelho_existe = caminho is not None and os.path.exists(caminho)
        if linha_existe is not None or espelho_existe:
            falhas.append(
                f'apos excluir: linha_existe={linha_existe is not None} '
                f'espelho_existe={espelho_existe}'
            )
            print('[FALHOU] exclusão do tópico')
        else:
            print('[OK] exclusão do tópico: sem linha e sem espelho órfão')

        cliente.post('/auth/logout')
    finally:
        # limpeza: apaga a linha do usuário (o evento after_delete remove a pasta)
        with app_modulo.app.app_context():
            usuario = User.query.filter_by(email=EMAIL).first()
            if usuario is not None:
                db.session.delete(usuario)
                db.session.commit()
        shutil.rmtree(pasta_tmp, ignore_errors=True)

    print()
    if falhas:
        print('=== RESULTADO: FALHOU ===')
        for item in falhas:
            print(' -', item)
        return 1
    print('=== RESULTADO: OK ===')
    print('espelho JSON em sincronia com o SQLite em todas as etapas de escrita.')
    return 0


if __name__ == '__main__':
    sys.exit(principal())
