#!/usr/bin/env python3
"""
anotar_partitura — escreve o nome de cada nota embaixo da pauta, no PDF original.

Le os glifos SMuFL do PDF (export do MuseScore/Dorico: fontes Leland, Bravura,
Petaluma...) e as linhas da pauta desenhadas em vetor. Com clave + armadura +
acidentes, calcula a altura de cada cabeca de nota e estampa o nome. O PDF de
saida e o original com uma camada de texto a mais: nada e re-desenhado.

Uso:  uv run anotar_partitura.py "partitura.pdf"

Baseado na tecnica de extracao vetorial de vitorfornaro/awesome-music-sheets
(tools/vector_extract.py).
"""
import argparse
import collections
import os
import re
import sys

try:                      # PyMuPDF >= 1.24 usa o nome pymupdf; fitz e o alias antigo
    import pymupdf as fitz
except ImportError:
    import fitz

# --------------------------------------------------------- perfis de fonte
# Dois mundos de codificacao:
#   smufl  -> MuseScore/Dorico (Leland, Bravura, Petaluma...): codepoints padrao SMuFL
#   sonata -> Finale/Sibelius (Maestro, Opus...): layout legado Adobe Sonata
# Cada glifo e traduzido para um TIPO no momento da coleta, e o resto do codigo
# nao sabe de qual fonte veio.
#
# indice diatonico da LINHA SUPERIOR da pauta (C0 == 0):
#   clave de sol -> linha de cima = F5 = 5*7+3 = 38
#   clave de fa  -> linha de cima = A3 = 3*7+5 = 26
#   clave de do  -> linha de cima = G4 = 4*7+4 = 32
#
# "cabecas" mapeia o codepoint para a DURACAO BASE da figura, em tempos de seminima
# (semibreve 4, minima 2, seminima 1). Bandeirola/beam divide isso por 2 a cada nivel.
PERFIS = {
    "smufl": {
        "cabecas": {0xE0A0: 8, 0xE0A1: 8, 0xE0A2: 4, 0xE0A3: 2, 0xE0A4: 1},
        "acidentes": {0xE260: 'b', 0xE261: 'n', 0xE262: '#', 0xE263: '##', 0xE264: 'bb'},
        "claves": {0xE050: 38, 0xE051: 38, 0xE052: 38, 0xE053: 38, 0xE054: 38,
                   0xE062: 26, 0xE063: 26, 0xE064: 26, 0xE065: 26, 0xE05C: 32},
        # bandeirola -> quantos niveis (1 = colcheia, 2 = semicolcheia...). Par = cima/baixo.
        "bandeiras": {0xE240: 1, 0xE241: 1, 0xE242: 2, 0xE243: 2, 0xE244: 3, 0xE245: 3,
                      0xE246: 4, 0xE247: 4, 0xE248: 5, 0xE249: 5, 0xE24A: 6, 0xE24B: 6},
        "pontos": {0xE1E7},
        # o pontinho do ritornello tem codepoint SO dele: E044 e um ponto (vem em par
        # vertical), E043 ja e o par inteiro. Fora de "pontos" de proposito — ali eles
        # virariam ponto de aumento e esticariam a nota anterior.
        "pontos_rep": {0xE043, 0xE044},
        "pausas": {0xE4E2: 8, 0xE4E3: 4, 0xE4E4: 2, 0xE4E5: 1, 0xE4E6: 0.5,
                   0xE4E7: 0.25, 0xE4E8: 0.125, 0xE4E9: 0.0625, 0xE4EA: 0.03125},
    },
    "sonata": {
        # confirmados nos PDFs de teste: 'oe'=cabeca preta, ponto=branca, w=semibreve,
        # &=clave de sol (aparece 1x por pauta), #/b/n=acidentes.
        "cabecas": {0x153: 1, 0x2D9: 2, 0x77: 4},
        "acidentes": {0x62: 'b', 0x6E: 'n', 0x23: '#'},
        "claves": {0x26: 38, 0x3F: 26, 0x42: 32},   # sol confirmado; fa/do pelo layout Sonata
        # medidos no The-chicken/Song_of_somg: minusculo = haste pra cima, MAIUSCULO = pra
        # baixo. So entram os niveis que eu vi de fato; fusa nao foi medida, fica de fora.
        "bandeiras": {0x6A: 1, 0x4A: 1, 0x72: 2, 0x52: 2},
        # 0x2E no Maestro/Finale; 0x2122 e o ponto do Sibelius, que mora na fonte
        # OpusSpecialStd — sem ele toda pausa pontuada do The-chicken saia curta.
        "pontos": {0x2E, 0x2122},
        # na Sonata nao ha glifo proprio: o ritornello usa o MESMO ponto de aumento, e
        # quem separa os dois e o par vertical encostado na barra (`_e_ritornello`)
        "pontos_rep": set(),
        "pausas": {0x2211: 4, 0xD3: 2, 0x152: 1, 0x2030: 0.5, 0x2248: 0.25},
    },
}

# prefixo de nome de fonte -> perfil. Fontes de CIFRA ("OpusChordsSans") sao
# descartadas: o 'b' de "Bb" viraria bemol.
FONTES_MUSICA = [
    ("Leland", "smufl"), ("Bravura", "smufl"), ("Petaluma", "smufl"),
    ("Emmentaler", "smufl"), ("MuseJazz", "smufl"), ("Sebastian", "smufl"),
    ("November", "smufl"), ("Gonville", "smufl"), ("Finale Maestro", "smufl"),
    ("Maestro", "sonata"), ("Opus", "sonata"), ("Sonata", "sonata"),
    ("Petrucci", "sonata"), ("Engraver", "sonata"), ("Inkpen", "sonata"),
]
FONTES_IGNORADAS = ("Chord", "Figured", "Percussion")


def perfil_da_fonte(nome):
    if any(k in nome for k in FONTES_IGNORADAS):
        return None
    for prefixo, perfil in FONTES_MUSICA:
        if nome.startswith(prefixo):
            return perfil
    return None


DIATONICAS = ['C', 'D', 'E', 'F', 'G', 'A', 'B']
SOLFEJO = {'C': 'Do', 'D': 'Re', 'E': 'Mi', 'F': 'Fa', 'G': 'Sol', 'A': 'La', 'B': 'Si'}
ORDEM_SUSTENIDOS = ['F', 'C', 'G', 'D', 'A', 'E', 'B']
ORDEM_BEMOIS = ['B', 'E', 'A', 'D', 'G', 'C', 'F']

# nomes de nota ja escritos na partitura (para --limpar)
# Sem digito no fim: "G7"/"C7" e cifra, nao nome de nota.
RE_NOME_NOTA = re.compile(r'^(Do|Re|Mi|Fa|Sol|La|Si|[A-G])(#|##|b|bb|)$')
_SOLFEJO_SET = set(SOLFEJO.values())


def familia(txt):
    """'dore' para Do/Re/Mi..., 'letras' para C/D/E... — usado por --limpar."""
    return 'dore' if txt.rstrip('#b') in _SOLFEJO_SET else 'letras'



# ------------------------------------------------------------------- coleta
def escala(pg):
    """Fator da pagina em relacao ao A4 de referencia (595x842), pela altura."""
    return pg.rect.height / 842.0


def coletar(pg, com_ritmo=False):
    """Glifos musicais, spans de texto comum, linhas horizontais e verticais.

    Com `com_ritmo`, tambem devolve os BEAMS (7o item) e inclui em `glifos` as
    bandeirolas, os pontos de aumento e as pausas. Fica atras de uma flag porque
    varios scripts desempacotam o resultado em 6 nomes.
    """
    glifos, textos = [], []
    for b in pg.get_text("rawdict")["blocks"]:
        for l in b.get("lines", []):
            for s in l.get("spans", []):
                base = s.get("font", "").split('+')[-1]
                perfil = perfil_da_fonte(base)
                if perfil:
                    P = PERFIS[perfil]
                    # A cabeca de nota e desenhada SOBRE a linha de base do glifo, mas o
                    # bbox que o PyMuPDF devolve tem a altura da linha de texto inteira
                    # (ascender..descender). Reconstroi a base a partir das metricas do
                    # span — exato e por caractere, sem constante chutada por familia de
                    # fonte (as metricas variam de arquivo para arquivo).
                    ajuste = 0.5 * s.get("size", 0) * (s.get("ascender", 0)
                                                       + s.get("descender", 0))
                    for ch in s.get("chars", []):
                        cp, bb = ord(ch["c"]), ch["bbox"]
                        if cp in P["cabecas"]:
                            tipo, extra = "cabeca", P["cabecas"][cp]
                        elif cp in P["acidentes"]:
                            tipo, extra = "acc", P["acidentes"][cp]
                        elif cp in P["claves"]:
                            tipo, extra = "clave", P["claves"][cp]
                        elif com_ritmo and cp in P["bandeiras"]:
                            tipo, extra = "bandeira", P["bandeiras"][cp]
                        elif com_ritmo and cp in P["pontos"]:
                            tipo, extra = "ponto", None
                        elif com_ritmo and cp in P["pontos_rep"]:
                            tipo, extra = "ponto_rep", None
                        elif com_ritmo and cp in P["pausas"]:
                            tipo, extra = "pausa", P["pausas"][cp]
                        else:
                            continue
                        glifos.append({"tipo": tipo, "extra": extra,
                                       "x": (bb[0] + bb[2]) / 2,
                                       "y": (bb[1] + bb[3]) / 2 + ajuste,
                                       "sz": s.get("size", 0),
                                       "x0": bb[0], "x1": bb[2], "y0": bb[1], "y1": bb[3]})
                else:
                    # Quebra o span em PALAVRAS: o PyMuPDF funde rotulos vizinhos num
                    # unico span ("Fa La"), e ai o nome de nota nao seria reconhecido.
                    corpo = s.get("size", s["bbox"][3] - s["bbox"][1])
                    base_y = s.get("origin", (0, s["bbox"][3]))[1]
                    palavra = []
                    for ch in list(s.get("chars", [])) + [None]:
                        # Quebra por espaco, por folga em x, e tambem antes de MAIUSCULA
                        # quando o acumulado ja e um nome de nota: o plugin cola os nomes
                        # sem espaco ("FaLa"). Nao parte "Sib" nem "Do#" (minusculo/simbolo).
                        quebra = (ch is None or not ch["c"].strip()
                                  or (palavra and ch["bbox"][0] - palavra[-1]["bbox"][2] > 0.22 * corpo)
                                  or (palavra and ch["c"].isupper()
                                      and RE_NOME_NOTA.match(''.join(c["c"] for c in palavra))))
                        if quebra and palavra:
                            textos.append({
                                "txt": ''.join(c["c"] for c in palavra),
                                "bbox": (palavra[0]["bbox"][0], s["bbox"][1],
                                         palavra[-1]["bbox"][2], s["bbox"][3]),
                                "fonte": base, "base_y": base_y, "corpo": corpo,
                                "x0": palavra[0]["bbox"][0], "x1": palavra[-1]["bbox"][2]})
                            palavra = []
                        if ch is not None and ch["c"].strip():
                            palavra.append(ch)

    # Os limiares abaixo sao os valores validados em A4 (595x842) multiplicados pela
    # ESCALA da pagina: o mesmo A4 aparece gravado em escalas bem diferentes (ja vi
    # 595x842 e 2976x4209 na mesma pasta). Em A4 o comportamento e identico ao de antes.
    k = escala(pg)
    esp_max = 1.0 * k             # espessura maxima de um traco "fino"
    comp_min = 20.0 * k           # comprimento minimo de uma horizontal
    alt_min = 4.0 * k             # altura minima de uma vertical

    horiz, vert, formas, caminhos, beams = [], [], [], [], []
    for p in pg.get_drawings():
        r = p["rect"]
        if r.height < 250 * k and r.width < 250 * k:   # hastes, beams, ligaduras, colchetes
            formas.append({"x": (r.x0 + r.x1) / 2, "y": (r.y0 + r.y1) / 2,
                           "x0": r.x0, "x1": r.x1, "y0": r.y0, "y1": r.y1})
        if p.get("fill") is not None and r.width > 0 and r.height > 0:
            caminhos.append({"x0": r.x0, "x1": r.x1, "y0": r.y0, "y1": r.y1,
                             "w": r.width, "h": r.height,
                             "curvas": sum(1 for it in p["items"] if it[0] == "c")})
        if com_ritmo:
            b = _beam(p)
            if b:
                beams.append(b)
        for it in p["items"]:
            if it[0] == "l":
                p1, p2 = it[1], it[2]
            elif it[0] == "re":                      # linha fina desenhada como retangulo
                r = it[1]
                if r.height < esp_max and r.width > comp_min:
                    horiz.append((round((r.y0 + r.y1) / 2, 2), r.x0, r.x1))
                elif r.width < 1.2 * esp_max and r.height > alt_min:
                    vert.append({"x": (r.x0 + r.x1) / 2, "y0": r.y0, "y1": r.y1, "h": r.height})
                continue
            else:
                continue
            if abs(p1.y - p2.y) < esp_max and abs(p2.x - p1.x) > comp_min:
                horiz.append((round(p1.y, 2), min(p1.x, p2.x), max(p1.x, p2.x)))
            elif abs(p1.x - p2.x) < 1.2 * k and abs(p2.y - p1.y) > alt_min:
                vert.append({"x": p1.x, "y0": min(p1.y, p2.y), "y1": max(p1.y, p2.y),
                             "h": abs(p2.y - p1.y)})
    if com_ritmo:
        return glifos, textos, horiz, vert, formas, caminhos, beams
    return glifos, textos, horiz, vert, formas, caminhos


def _beam(p):
    """Barra de ligacao (beam) -> paralelogramo preenchido, fino e inclinado.

    Nao da para usar a altura do bbox: um beam longo e inclinado tem bbox alto. A
    espessura tem de ser medida NA BORDA — os dois y's que existem em x0 e em x1.
    Devolve as duas retas de topo/base para saber onde o beam passa em cada x.
    """
    if p.get("fill") is None:
        return None
    pts = []
    for it in p["items"]:
        if it[0] == "l":
            pts += [(it[1].x, it[1].y), (it[2].x, it[2].y)]
        elif it[0] == "re":
            r = it[1]
            pts += [(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)]
        elif it[0] == "qu":
            pts += [(q.x, q.y) for q in it[1]]
        else:
            return None                      # tem curva: e ligadura, cabeca ou pausa
    if len(pts) < 4:
        return None
    xs = [q[0] for q in pts]
    x0, x1 = min(xs), max(xs)
    larg = x1 - x0
    if larg <= 0:
        return None
    tol = max(0.02 * larg, 0.05)
    esq = [q[1] for q in pts if q[0] <= x0 + tol]
    dir_ = [q[1] for q in pts if q[0] >= x1 - tol]
    if len(esq) < 2 or len(dir_) < 2:
        return None                          # triangulo, cunha: nao e beam
    return {"x0": x0, "x1": x1, "larg": larg,
            "topo0": min(esq), "topo1": min(dir_),
            "base0": max(esq), "base1": max(dir_),
            "esp0": max(esq) - min(esq), "esp1": max(dir_) - min(dir_)}


def _cobertura(segs):
    """Comprimento total coberto por segmentos, sem contar sobreposicao duas vezes."""
    total, fim = 0.0, None
    for a, b in sorted(segs):
        if fim is None or a > fim:
            total += b - a
            fim = b
        elif b > fim:
            total += b - fim
            fim = b
    return total


def _passo_dominante(ys, limite):
    """Vao mais REPETIDO entre niveis vizinhos — o passo da pauta, sem escala externa.

    As 5 linhas de uma pauta geram 4 vaos iguais, entao o vao de pauta e o mais
    frequente por construcao. A tolerancia e RELATIVA ao proprio vao (8%), o que torna a
    estimativa livre de escala: serve para o A4 em pontos e para o screenshot em pixels.
    Antes isso saia de `altura/842`, que supoe a proporcao do A4 — e numa pagina de outra
    proporcao a faixa plausivel escorregava e a pauta simplesmente nao se formava.
    """
    vaos = [b - a for a, b in zip(ys, ys[1:]) if 0 < b - a <= limite]
    if not vaos:
        return None
    melhor, quantos = None, 0
    for v in vaos:
        grupo = [x for x in vaos if abs(x - v) <= 0.08 * v]
        # empate vai para o MENOR: o vao entre linhas e menor que o vao entre sistemas
        if len(grupo) > quantos or (len(grupo) == quantos and v < melhor):
            melhor, quantos = sum(grupo) / len(grupo), len(grupo)
    return melhor


def pautas(horiz, largura_pagina, altura_pagina):
    """Agrupa as linhas horizontais em pautas: 5 linhas longas e igualmente espacadas.

    Filtra por comprimento (linha de pauta atravessa o sistema; beam/crescendo nao) e
    exige espacamento uniforme, senao um beam colado na pauta entra no lugar de uma linha.
    Os limiares de COMPRIMENTO sao fracoes da pagina; os de ALTURA saem do proprio passo
    medido entre as linhas, porque o passo de pauta nao acompanha o tamanho da pagina.
    """
    niveis = {}
    for y, x0, x1 in horiz:
        niveis.setdefault(round(y, 1), []).append((x0, x1))
    if not niveis:
        return []

    # Junta niveis quase coincidentes (mesma linha desenhada em duas passadas). Duas
    # regras importam aqui: a cobertura do grupo e a UNIAO dos segmentos (somando, um
    # punhado de tracos curtos empilhados virava "linha longa" fantasma), e o y do
    # grupo e o do nivel de MAIOR cobertura (a linha real), nao o primeiro.
    # A JUNCAO continua ancorada na pagina, nao no passo estimado: derivar `junta_max` do
    # passo dominante dos niveis BRUTOS e circular e falha feio — quando o palpite bruto
    # sai grande, a juncao come as linhas vizinhas e a pauta deixa de existir (medido: o
    # cadernin caiu de 4 sistemas para 1). Aqui um valor pequeno e conservador basta,
    # porque juntar de menos e barato: a busca por periodicidade tolera nivel repetido.
    teto_vao = 0.25 * altura_pagina
    junta_max = 1.2 * altura_pagina / 842.0
    grupos = []
    for y, segs in sorted(niveis.items()):
        c = _cobertura(segs)
        if grupos and y - grupos[-1]["ult"] < junta_max:
            g = grupos[-1]
            g["segs"].extend(segs)
            g["ult"] = y
            if c > g["dom"]:
                g["dom"], g["y"] = c, y
        else:
            grupos.append({"y": y, "ult": y, "segs": list(segs), "dom": c})
    juntos = [(g["y"], _cobertura(g["segs"])) for g in grupos]

    corte = 0.15 * largura_pagina
    longas = sorted((y, c) for y, c in juntos if c >= corte and c < largura_pagina * 0.99)
    if len(longas) < 5:
        return []
    ys = [y for y, _ in longas]

    # Passo tipico entre linhas de pauta = vao mais repetido entre as linhas LONGAS,
    # com tolerancia relativa: vao de colchete (~3/4 do passo) contamina a media e
    # desalinha a progressao o suficiente para escolher a linha errada la na 5a.
    d = _passo_dominante(ys, teto_vao)
    if not d:
        return []
    tol = 0.28 * d

    # Procura 5 linhas em PROGRESSAO de passo d — por periodicidade, nao por
    # adjacencia, o que tolera beam/colchete intercalado. Entre os candidatos de cada
    # degrau, prefere o MAIS LONGO: linha de pauta cruza o sistema, colchete nao.
    # As sementes sao testadas da linha MAIS LONGA para a mais curta, para a pauta
    # verdadeira se formar antes que uma fantasma consuma as linhas dela.
    ordem = sorted(range(len(longas)), key=lambda i: (-longas[i][1], ys[i]))
    usados, achadas = set(), []
    for i in ordem:
        if i in usados:
            continue
        y = ys[i]
        linhas, idx = [y], [i]
        for m in range(1, 5):
            alvo = y + m * d
            melhor = None
            for j in range(len(longas)):
                if j in usados or j == i or abs(ys[j] - alvo) > tol:
                    continue
                if melhor is None or (longas[j][1], -abs(ys[j] - alvo)) > \
                        (longas[melhor][1], -abs(ys[melhor] - alvo)):
                    melhor = j
            if melhor is None:
                break
            linhas.append(ys[melhor])
            idx.append(melhor)
        if len(linhas) < 5:
            continue
        # As 5 linhas de uma pauta tem praticamente o mesmo comprimento. Se uma delas
        # for muito mais curta, o grupo pegou uma linha que nao e de pauta.
        cobs = [longas[j][1] for j in idx]
        if min(cobs) < 0.55 * max(cobs):
            continue
        achadas.append(sorted(linhas))
        usados.update(idx)
    return sorted(achadas, key=lambda g: g[0])


# ------------------------------------------- glifos por CONTORNO (sem fonte)
# Alguns PDFs convertem os simbolos musicais em curvas, e ai nao ha caractere para
# ler. Mas a geometria e inconfundivel quando medida em ESPACOS de pauta:
#   cabeca de nota  ~1.3 x 1.05   preenchida, com curva
#   sustenido       ~1.0 x 2.7    centro na altura da nota
#   bequadro        ~0.7 x 2.6    centro na altura da nota, mais estreito
#   bemol           ~0.8 x 2.5    bojo NA nota, haste acima -> nota 1/2 espaco abaixo
#   clave de sol    ~2.6 x 7.1
# Medido no acervo do Manuel: 435 sustenidos, 234 bequadros, 114 bemois.
CORPO_SPAN = 0.50         # corpo do nome, em fracao da altura da pauta
CABECA_W = (1.05, 1.60)
CABECA_H = (0.80, 1.35)
ACC_W = (0.50, 1.20)
ACC_H = (2.20, 3.10)
ACC_H_ALTO = 3.40       # teto para o acidente que o modo imagem ja reconheceu
ACC_W_LARGO = 1.25      # idem, largura, so para o sustenido reconhecido pelo modo imagem
CURVAS_VAZIA = 14        # cabeca vazada tem contorno de fora E de dentro: o dobro de curvas
PONTO_D = (0.22, 0.60)   # ponto de aumento: redondinho, menos de meio espaco


def glifos_de_contorno(caminhos, sistemas):
    """Reconstroi cabecas, acidentes e claves a partir da geometria das curvas."""
    glifos = []
    for linhas in sistemas:
        esp = (linhas[-1] - linhas[0]) / 4.0
        topo, base = linhas[0], linhas[-1]
        na_faixa = lambda c: topo - 5 * esp < (c["y0"] + c["y1"]) / 2 < base + 5 * esp
        aqui = [c for c in caminhos if na_faixa(c)]

        # clave: a forma bem alta a esquerda do sistema
        claves = [c for c in aqui if c["h"] / esp > 5.5 and 1.5 < c["w"] / esp < 4.0]
        # Nao existe nota antes da clave. O que tem cara de cabeca ali e letra de titulo na
        # margem (o Sambrass tem o nome da musica escrito na vertical). Alem do nome solto,
        # ela era a "primeira nota" do sistema, e todo sustenido da armadura ficava depois
        # dela: nenhum era lido como armadura.
        # A borda DIREITA da clave: a bolinha de baixo dela tambem tem cara de cabeca.
        x_clave = min((c["x1"] for c in claves), default=None)
        cabecas = [c for c in aqui
                   if CABECA_W[0] <= c["w"] / esp <= CABECA_W[1]
                   and CABECA_H[0] <= c["h"] / esp <= CABECA_H[1] and c["curvas"]]
        # Trava: o lixo antes da clave sao 1 ou 2 manchas. Se fosse apagar mais que isso,
        # a "clave" provavelmente e um grupo de notas alto no meio da linha (a clave de
        # verdade nao foi reconhecida), e apagar levaria notas reais junto.
        if x_clave is not None:
            depois = [c for c in cabecas if (c["x0"] + c["x1"]) / 2 > x_clave]
            if len(cabecas) - len(depois) <= 3:
                cabecas = depois
        if not cabecas:
            continue
        larg_nota = sorted(c["w"] for c in cabecas)[len(cabecas) // 2]
        for c in cabecas:
            # sem codepoint, o que separa minima de seminima e o buraco no meio:
            # a cabeca vazada tem duas curvas fechadas, a preta so uma.
            vazia = c["curvas"] >= CURVAS_VAZIA
            glifos.append({"tipo": "cabeca", "extra": 2 if vazia else 1, "vazia": vazia,
                           "sz": c["w"],
                           "x": (c["x0"] + c["x1"]) / 2, "y": (c["y0"] + c["y1"]) / 2,
                           "x0": c["x0"], "x1": c["x1"], "y0": c["y0"], "y1": c["y1"]})

        for c in aqui:
            if (PONTO_D[0] <= c["w"] / esp <= PONTO_D[1]
                    and PONTO_D[0] <= c["h"] / esp <= PONTO_D[1]
                    and abs(c["w"] - c["h"]) < 0.18 * esp and c["curvas"]):
                glifos.append({"tipo": "ponto", "extra": None, "sz": c["w"],
                               "x": (c["x0"] + c["x1"]) / 2, "y": (c["y0"] + c["y1"]) / 2,
                               "x0": c["x0"], "x1": c["x1"], "y0": c["y0"], "y1": c["y1"]})

        for c in claves:
            glifos.append({"tipo": "clave", "extra": 38,      # so clave de sol no acervo
                           "x": (c["x0"] + c["x1"]) / 2, "y": (c["y0"] + c["y1"]) / 2,
                           "x0": c["x0"], "x1": c["x1"], "y0": c["y0"], "y1": c["y1"]})

        # Onde a armadura acaba: na primeira nota. A letra da musica embaixo da pauta tem
        # cara de cabeca (o "o" e o "a"), e quando ela comecava antes dos sustenidos,
        # nenhum deles entrava na armadura. Nota de verdade nao passa de 3 linhas
        # suplementares abaixo (3 espacos); a letra fica a 3,6 ou mais.
        perto = [c for c in cabecas
                 if topo - 4.0 * esp < (c["y0"] + c["y1"]) / 2 < base + 3.25 * esp]
        x_primeira = min(c["x0"] for c in (perto or cabecas))
        for c in aqui:
            # o modo imagem ja reconheceu o simbolo: aceita acidente um pouco mais alto
            teto = ACC_H_ALTO if c.get("simbolo") else ACC_H[1]
            largo = ACC_W_LARGO if c.get("simbolo") == '#' else ACC_W[1]
            if not (ACC_W[0] <= c["w"] / esp <= largo
                    and ACC_H[0] <= c["h"] / esp <= teto):
                continue
            cy = (c["y0"] + c["y1"]) / 2
            viz = [h for h in cabecas
                   if -0.2 * esp <= h["x0"] - c["x1"] < 1.3 * esp
                   and abs((h["y0"] + h["y1"]) / 2 - cy) < 0.8 * esp]
            if viz:
                h = min(viz, key=lambda h: h["x0"] - c["x1"])
                dy = (((h["y0"] + h["y1"]) / 2) - cy) / esp
            elif c["x1"] < x_primeira:
                dy = None          # candidato a armadura: nao tem nota colada
            else:
                continue           # pausa, bandeirola: nao e acidente
            # bemol tem o bojo NA nota, entao a nota fica meio espaco abaixo do centro
            if dy is not None and dy >= 0.30:
                simbolo = 'b'
            elif c["w"] >= 0.64 * larg_nota:
                simbolo = '#'
            else:
                simbolo = 'n'
            # na armadura o bemol nao tem nota vizinha: usa a largura para separar
            if dy is None and 'b' != simbolo and c["w"] < 0.72 * larg_nota:
                simbolo = 'n'
            # o modo imagem ja olhou os pixels e sabe qual dos tres e
            simbolo = c.get("simbolo") or simbolo
            glifos.append({"tipo": "acc", "extra": simbolo,
                           "x": (c["x0"] + c["x1"]) / 2,
                           "y": cy + (0.5 * esp if simbolo == 'b' else 0.0),
                           "x0": c["x0"], "x1": c["x1"], "y0": c["y0"], "y1": c["y1"]})
    return glifos


# ------------------------------------------------------------------- alturas
def indice_diatonico(cy, linhas, topo_ref):
    """Posicao vertical -> indice diatonico (C0 == 0)."""
    span = linhas[-1] - linhas[0]
    meio_espaco = span / 8.0
    passos = round((linhas[0] - cy) / meio_espaco)
    return topo_ref + passos


def armadura(glifos, linhas, x_clave, topo_ref, cabecas):
    """Le a armadura de clave -> alteracoes por letra + os x que nao sao acidente solto.

    A armadura e o grupo contiguo logo depois da clave, e para no primeiro acidente que
    tenha uma CABECA DE NOTA colada a direita, na mesma altura — esse e da nota.

    So medir "esta antes da primeira nota" nao serve: o acidente da primeira nota fica
    a 1-2pt dela, dentro de qualquer margem razoavel, e ia para a armadura — a nota
    perdia o sustenido e o tom saia errado para a linha toda.

    Nao da para checar as LETRAS canonicas (F C G D...) aqui: a posicao vertical do
    glifo de bemol nao e a da nota (o bojo fica abaixo do centro da caixa), e a checagem
    passava a rejeitar armadura de bemol.
    """
    span = linhas[-1] - linhas[0]
    accs = sorted([g for g in glifos if g["tipo"] == "acc" and g["extra"] in ('#', 'b')
                   and g["x0"] >= x_clave], key=lambda g: g["x0"])

    def colada(g):
        """Nota logo a direita e na mesma altura: o acidente e dela, nao da armadura.

        O limiar de 0.25 span vem de medicao: acidente de NOTA fica a ~0.09 span da
        cabeca; acidente de ARMADURA, a 0.49 span ou mais (mesmo em sistema de
        continuacao, que nao tem formula de compasso no meio).
        """
        return any(-0.1 * span <= h["x0"] - g["x1"] < 0.25 * span
                   and abs(h["y"] - g["y"]) < 0.35 * span for h in cabecas)

    entre, borda = [], x_clave
    for g in accs:
        if g["x0"] - borda > 2.0 * span or colada(g) or len(entre) >= 7:
            break
        entre.append(g)
        borda = g["x1"]

    s = sum(1 for g in entre if g["extra"] == '#')
    b = sum(1 for g in entre if g["extra"] == 'b')
    if s and not b:
        return {n: '#' for n in ORDEM_SUSTENIDOS[:s]}, {g["x"] for g in entre}
    if b and not s:
        return {n: 'b' for n in ORDEM_BEMOIS[:b]}, {g["x"] for g in entre}
    return {}, set()


SEMITONS = [0, 2, 4, 5, 7, 9, 11]          # C D E F G A B dentro da oitava


def midi_de(idx, alt):
    """Indice diatonico (C0 == 0) + alteracao -> numero MIDI (C0 == 12)."""
    desvio = {'': 0, '#': 1, 'b': -1, '##': 2, 'bb': -2}.get(alt, 0)
    return 12 + 12 * (idx // 7) + SEMITONS[idx % 7] + desvio


def nome(idx, alt, sistema):
    letra = DIATONICAS[idx % 7]
    base = SOLFEJO[letra] if sistema == 'dore' else letra
    return base + alt


# -------------------------------------------------------------------- duracao
BEAM_ESP = (0.22, 1.00)      # espessura de um beam, em espacos de pauta
BEAM_LARG = 0.35             # largura minima (o "gancho" de nota solta e curtinho)


def _haste_de(h, vert, esp):
    """A haste da cabeca: vertical colada na borda esquerda (pra baixo) ou direita (pra cima).

    O que define a haste e ela ENCOSTAR na cabeca: uma das pontas cai em cima do
    centro da cabeca. Sem essa exigencia, a haste da apojatura vizinha entra como
    candidata, ganha por ser mais comprida, e a nota perde os beams dela.
    """
    melhor = None
    for v in vert:
        if v["h"] < 1.2 * esp:
            continue
        sobe = (abs(v["x"] - h["x1"]) < 0.45 * esp
                and abs(v["y1"] - h["y"]) < 0.6 * esp and v["y0"] < h["y"] - 0.9 * esp)
        desce = (abs(v["x"] - h["x0"]) < 0.45 * esp
                 and abs(v["y0"] - h["y"]) < 0.6 * esp and v["y1"] > h["y"] + 0.9 * esp)
        if not (sobe or desce):
            continue
        if melhor is None or v["h"] > melhor["h"]:
            melhor = v
    return melhor


def _niveis(hs, beams, bandeiras, esp):
    """Quantos beams/bandeirolas cortam a haste -> 1 = colcheia, 2 = semicolcheia..."""
    if hs is None:
        return 0
    sx = hs["x"]
    n = 0
    for b in beams:
        if b["larg"] < BEAM_LARG * esp or not (b["x0"] - 0.3 * esp <= sx <= b["x1"] + 0.3 * esp):
            continue
        if not (BEAM_ESP[0] * esp <= b["esp0"] <= BEAM_ESP[1] * esp
                and BEAM_ESP[0] * esp <= b["esp1"] <= BEAM_ESP[1] * esp):
            continue
        t = min(1.0, max(0.0, (sx - b["x0"]) / b["larg"]))
        yc = (b["topo0"] + (b["topo1"] - b["topo0"]) * t
              + b["base0"] + (b["base1"] - b["base0"]) * t) / 2
        if hs["y0"] - 0.7 * esp <= yc <= hs["y1"] + 0.7 * esp:
            n += 1
    if n:
        return n
    for g in bandeiras:
        if (-0.4 * esp < g["x"] - sx < 2.2 * esp
                and hs["y0"] - 0.8 * esp <= g["y"] <= hs["y1"] + 0.8 * esp):
            n = max(n, g["extra"])
    return n


GRACA = 0.85            # cabeca menor que isso x a mediana e apojatura (nao ocupa tempo)
# O arco de uma ligadura longa sobe junto: com o limite em 2,2 espacos, a ligadura
# de uma semibreve para a seguinte ficava de fora. Quem separa ligadura de fraseado
# nao e o tamanho do arco, e sim as duas cabecas serem vizinhas e da mesma altura.
LIG_ALT = 4.0           # altura maxima do arco, em espacos de pauta
LIG_LARG = (0.55, 32.0) # largura minima e maxima do arco


def ligaduras_de(caminhos, notas, esp, pausas=(), escritos=()):
    """({continua: comeca}, entra_de_cima, sai_pro_proximo).

    Os dois booleanos sao a ligadura partida no fim do sistema: o gravador desenha
    METADE do arco saindo da ultima nota e a outra metade chegando na primeira nota
    da pauta de baixo. Cada metade sozinha so tem uma ponta em cima de uma cabeca.

    Ligadura de VALOR e um arco entre duas cabecas VIZINHAS e de MESMA altura. Com
    alturas diferentes o arco e fraseado (slur) e nao muda nome nenhum. Exigir que
    sejam vizinhas e o que separa a ligadura de um fraseado longo que por acaso
    comeca e termina na mesma nota — sem isso, "G ... G" com meio compasso no meio
    viraria uma nota so.

    O acidente atravessa a barra pela ligadura: um Gb ligado ao compasso seguinte
    continua Gb, mesmo sem bemol escrito ali. Por isso, alteracao diferente so vira
    fraseado quando as duas cabecas estao no mesmo compasso ou quando a segunda tem
    acidente escrito (`escritos` sao as posicoes em `notas` com acidente proprio).
    """
    if not notas:
        return {}, False, False
    arcos = [c for c in caminhos
             if 2 <= c["curvas"] <= 4 and c["h"] <= LIG_ALT * esp
             and LIG_LARG[0] * esp <= c["w"] <= LIG_LARG[1] * esp]

    def ponta(x, c):
        cand = [(k, n[0]) for k, n in enumerate(notas)
                if abs(n[0]["x"] - x) < 1.5 * esp
                and min(abs(n[0]["y"] - c["y0"]), abs(n[0]["y"] - c["y1"])) < 1.7 * esp]
        return min(cand, key=lambda kn: abs(kn[1]["x"] - x))[0] if cand else None

    out, entra, sai = {}, False, False
    ultima, primeira = notas[-1][0], notas[0][0]
    for c in arcos:
        i, j = ponta(c["x0"], c), ponta(c["x1"], c)
        if i is None and j == 0 and c["x0"] < primeira["x"] - 1.5 * esp:
            entra = True
            continue
        if j is None and i == len(notas) - 1 and c["x1"] > ultima["x"] + 1.5 * esp:
            sai = True
            continue
        if i is None or j is None or j != i + 1:
            continue
        if notas[i][2] != notas[j][2]:
            continue                       # alturas diferentes -> e fraseado
        if notas[i][3] != notas[j][3] and (notas[i][4] == notas[j][4] or j in escritos):
            continue
        xi, xj = notas[i][0]["x"], notas[j][0]["x"]
        if any(xi < p["x"] < xj for p in pausas):
            continue                       # tem pausa no meio: o som nao continua
        out[j] = i
    return out, entra, sai


def _par_vertical(p, pontos, esp):
    """O ponto tem um irmao logo acima ou abaixo, a um espaco: assinatura do ritornello."""
    return any(q is not p and abs(q["x"] - p["x"]) < 0.25 * esp
               and 0.6 * esp < abs(q["y"] - p["y"]) < 1.4 * esp for q in pontos)


def _e_ritornello(p, pontos, barras, esp):
    """Os dois pontinhos da barra de repeticao, que na fonte Sonata sao o mesmo '.'.

    Assinatura: par no MESMO x, um espaco de distancia, encostado numa barra de
    compasso. Sem isso eles viravam ponto de aumento da nota anterior.
    """
    if not any(abs(b - p["x"]) < 2.2 * esp for b in barras):
        return False
    return _par_vertical(p, pontos, esp)


def repeticoes_de(pontos, pontos_rep, barras, esp):
    """Barras de repeticao do sistema: [{x, abre, fecha}], na ordem de leitura.

    O par de pontinhos diz que aquela barra e ritornello; o LADO em que ele esta diz o
    resto: ponto a DIREITA da barra abre o trecho (|:), a ESQUERDA fecha (:|). Barra com
    par dos dois lados fecha e reabre no mesmo ponto (:|:), que e o normal entre duas
    partes seguidas.

    Barras vizinhas viram UMA: o fecha e desenhado como barra fina + barra grossa, e sem
    juntar as duas o mesmo ritornello sairia marcado duas vezes.

    Duas origens de pontinho, porque as fontes discordam: no SMuFL ele tem codepoint so
    dele (`pontos_rep`) e ja vale sozinho; na Sonata e o MESMO glifo do ponto de aumento,
    e o que o denuncia e o par vertical de um espaco.
    """
    pares = pontos_rep + [p for p in pontos if _par_vertical(p, pontos, esp)]
    if not pares or not barras:
        return []
    grupos = [[barras[0]]]
    for b in barras[1:]:
        if b - grupos[-1][-1] >= 1.6 * esp:
            grupos.append([])
        grupos[-1].append(b)
    out = []
    for g in grupos:
        e, d = g[0], g[-1]
        abre = any(0 < p["x"] - d < 2.4 * esp for p in pares)
        fecha = any(0 < e - p["x"] < 2.4 * esp for p in pares)
        if abre or fecha:
            out.append({"x": (e + d) / 2, "abre": abre, "fecha": fecha})
    return out


def _pontos_de(alvos, pontos, esp, folga_y):
    """Ponto de aumento -> quantos cada alvo (cabeca ou pausa) recebeu.

    A amarracao e 1:1 e no sentido PONTO -> alvo, igual a dos acidentes. Contar do
    outro lado ("tem ponto a direita?") faz o mesmo ponto valer para a nota dele e
    para a vizinha de tras, e o compasso sai com meio tempo a mais.
    """
    n = collections.Counter()
    for p in sorted(pontos, key=lambda p: p["x"]):
        cand = [a for a in alvos if 0.15 * esp < p["x"] - a["x1"] < 2.6 * esp
                and abs(p["y"] - a["y"]) < folga_y * esp]
        if cand:
            n[id(max(cand, key=lambda a: a["x1"]))] += 1
    return n


def duracao_das(cabecas, pausas, vert, beams, bandeiras, pontos, barras, esp):
    """(duracao das cabecas, duracao das pausas), em tempos de seminima.

    cabecas: id -> (duracao, e_apojatura).  pausas: id -> duracao.
    """
    # apojatura vem em corpo reduzido: comparar TAMANHO DE FONTE, nao largura da
    # cabeca — semibreve e mais larga que minima, e a minima virava apojatura.
    tam = sorted(h.get("sz") or 0 for h in cabecas)
    med = tam[len(tam) // 2] if tam else 0
    pontos = [p for p in pontos if not _e_ritornello(p, pontos, barras, esp)]
    n_pontos = _pontos_de(list(cabecas) + list(pausas), pontos, esp, 1.4)
    out = {}
    for h in cabecas:
        graca = bool(med) and (h.get("sz") or 0) < GRACA * med
        base = h.get("extra") or 1
        if base <= 1:
            base = base / (2 ** _niveis(_haste_de(h, vert, esp), beams, bandeiras, esp))
        elif h.get("vazia") and _haste_de(h, vert, esp) is None:
            base = 4          # cabeca vazada SEM haste so pode ser semibreve
        d = n_pontos.get(id(h), 0)
        out[id(h)] = (base * (2 - 0.5 ** d) if d else base, graca)
    out_p = {id(p): p["extra"] * (2 - 0.5 ** n_pontos[id(p)]) if n_pontos.get(id(p))
             else p["extra"] for p in pausas}
    return out, out_p


# --------------------------------------------------------------------- leitura
APERTO_MIN = 0.60       # quanto um nome pode encolher para nao ir a uma 2a fileira bloqueada


def _filas(rotulos, fonte=None, tem_tinta=None):
    """Em que fileira cada nome cai (0 = a primeira): o nome que encosta no vizinho da
    esquerda sobe uma fileira. Mas se essa fileira bateria em tinta (`tem_tinta`: numeros
    de pistao, cifra, colchete), o nome fica na 1a, encolhido ate APERTO_MIN, e so se
    afasta para a direita se nem assim couber. O encolhimento fica em `r["aperto"]`, que
    vai e volta pelo editor: sem os obstaculos, o PDF baixado do site sai igual.
    Devolve `[(rotulo, fila, x0, x1, corpo)]`."""
    fonte = fonte or _fonte_nomes()
    ocupado, saida = {}, []
    for r in sorted((r for r in rotulos if r["texto"]), key=lambda r: r["x"]):
        c = r["corpo"]
        w1 = _largura(fonte, com_simbolos(r["texto"]), 1.0)
        passo = 1.05 * c if r.get("lado") == "baixo" else -1.05 * c

        def na_fila0(cc):
            x0 = max(r["x"] - w1 * cc / 2, ocupado.get(0, -1e9) + 0.1 * c)
            return 0, x0, cc

        if r.get("aperto"):
            fila, x0, cc = na_fila0(c * r["aperto"])
        else:
            x0, fila = r["x"] - w1 * c / 2, 0
            while ocupado.get(fila, -1e9) > x0 - 0.1 * c:
                fila += 1
            cc = c
            if fila:
                y = r["y_base"] + fila * passo
                if tem_tinta and tem_tinta(x0, x0 + w1 * c, y - 0.8 * c, y + 0.2 * c):
                    # cabe na 1a fileira com que tamanho, centrado na nota?
                    livre = 2 * (r["x"] - ocupado.get(0, -1e9) - 0.1 * c)
                    cc = max(min(c, livre / w1), c * APERTO_MIN)
                    r["aperto"] = cc / c
                    fila, x0, cc = na_fila0(cc)
        ocupado[fila] = x0 + w1 * cc
        saida.append((r, fila, x0, x0 + w1 * cc, cc))
    return saida


def lado_dos_nomes(faixas, rotulos=()):
    """Em cima, como no protocolo das mini partituras. Embaixo quando, em alguma linha,
    os nomes de cima nao cabem: a pilha de fileiras (a 2a fileira fica ACIMA da 1a)
    bate em tinta (segno, nome do autor, cifra); a 1a fileira sobe 45% ou mais do vao
    ate o sistema de cima (ali ela parece ser do sistema de cima); ou o topo da pilha
    passa de 80% do vao.

    Medido: Sambrass p.11 fica em cima; Strasbourg vai para baixo (segno e nome do
    autor na 1a linha); The-chicken vai para baixo (cifras).
    """
    if not faixas:
        return "cima"
    por_sis = {}
    for r in rotulos:
        por_sis.setdefault(r.get("sistema"), []).append(r)
    for f in faixas:
        c, alto = f["corpo"], f["cima"]
        for r, fila, x0, x1, _ in _filas(por_sis.get(f["sistema"], [])):
            if not fila:
                continue
            y = f["cima"] - fila * 1.05 * c
            alto = min(alto, y)
            if any(o[0] < x1 and o[1] > x0 and o[2] < y + 0.25 * c and o[3] > y - 0.8 * c
                   for o in f["obst"]):
                return "baixo"
        vao = max(f["topo"] - f["acima"], 1e-6)
        # a 1a fileira diz de que linha sao os nomes; o topo da pilha so nao pode chegar
        # perto do sistema de cima
        if (f["topo"] - f["cima"]) / vao >= 0.45 or (f["topo"] - alto) / vao >= 0.80:
            return "baixo"
    return "cima"


def ler_notas(pg, sistema, com_pausas=False, dados=None, com_repeticoes=False,
              com_barras=False):
    """Retorna (rotulos, existentes) — ou (rotulos, existentes, pausas) com `com_pausas`,
    e mais as barras de repeticao no fim com `com_repeticoes`.

    Com `com_barras`, sai tambem a lista de barras de compasso por pauta,
    `[{sl, xs, topo, base}]`. Ela e a MESMA que o nucleo usa para fazer o acidente valer
    ate o fim do compasso — recalcular por fora da errado (haste longa passa pelo filtro
    geometrico), e foi por isso que nao deu para dizer em que compasso cada cifra estava.

    Cada rotulo leva `dur`, a duracao lida em tempos de seminima.

    Com `dados`, usa uma coleta ja feita em vez de chamar `coletar(pg)` — e o que permite
    ao modo IMAGEM entregar os mesmos sete campos vindos de pixels. A pagina continua
    sendo usada para as dimensoes (`pg.rect`).
    """
    glifos, textos, horiz, vert, formas, caminhos, beams = (
        dados if dados is not None else coletar(pg, com_ritmo=True))
    sistemas = pautas(horiz, pg.rect.width, pg.rect.height)
    if not any(g["tipo"] == "cabeca" for g in glifos) and sistemas:
        # PDF com os simbolos convertidos em curvas: le pela geometria
        glifos = glifos_de_contorno(caminhos, sistemas)
    rotulos, existentes, pausas, pontas, repeticoes = [], [], [], [], []
    faixas = []
    tinta = _tinta_da_pagina(pg)
    # Segno, coda e afins vem nas fontes de TEXTO musical (BravuraText, LelandText...).
    # Nao sao nota nem texto para o resto do programa, mas sao tinta em cima da pauta:
    # sem isto o nome caia em cima do segno.
    simbolos = []
    for b in pg.get_text("rawdict")["blocks"]:
        for l in b.get("lines", []):
            for sp in l["spans"]:
                if sp["font"].endswith("Text"):
                    for ch in sp["chars"]:
                        if 0xE000 <= ord(ch["c"]) <= 0xF8FF:
                            simbolos.append(ch["bbox"])
    barras_pauta = []

    centros = [(s[0] + s[-1]) / 2 for s in sistemas]

    def mais_proximo(y):
        return min(range(len(centros)), key=lambda i: abs(y - centros[i]))

    for sidx, linhas in enumerate(sistemas):
        topo, base_l = linhas[0], linhas[-1]
        span = base_l - topo

        def na_pauta(g, folga=2.6):
            return (mais_proximo(g["y"]) == sidx
                    and topo - folga * span < g["y"] < base_l + folga * span)

        cabecas = sorted([g for g in glifos if g["tipo"] == "cabeca" and na_pauta(g)],
                         key=lambda g: (g["x"], g["y"]))
        if not cabecas:
            continue
        # Mesma cabeca desenhada DUAS vezes no mesmo ponto: ha edicoes que poem uma
        # cabeca vazada por cima da preta para abrir o buraco onde vai o nome da nota.
        # E uma nota so — e a figura e a preta, nao a vazada.
        unicas = []
        for h in cabecas:
            gemea = next((u for u in unicas
                          if abs(u["x"] - h["x"]) < 0.04 * span
                          and abs(u["y"] - h["y"]) < 0.08 * span), None)
            if gemea is None:
                unicas.append(h)
            elif (h.get("extra") or 1) < (gemea.get("extra") or 1):
                gemea.update(extra=h.get("extra"), vazia=h.get("vazia", False))
        cabecas = unicas

        claves = [g for g in glifos if g["tipo"] == "clave" and na_pauta(g, 1.4)]
        topo_ref = min(claves, key=lambda g: g["x"])["extra"] if claves else 38
        x_clave = min((g["x1"] for g in claves), default=topo - 999)

        alt_armadura, xs_armadura = armadura([g for g in glifos if na_pauta(g, 1.4)],
                                            linhas, x_clave, topo_ref, cabecas)

        acidentes = [g for g in glifos if g["tipo"] == "acc" and na_pauta(g)
                     and g["x"] not in xs_armadura]

        # barras de compasso: verticais que cobrem a pauta inteira e nao sao haste
        def eh_haste(v):
            return any(abs(h["x"] - v["x"]) < 0.35 * span
                       and (v["y0"] - 0.2 * span <= h["y"] <= v["y0"] + 0.45 * span
                            or v["y1"] - 0.45 * span <= h["y"] <= v["y1"] + 0.2 * span)
                       for h in cabecas)

        barras = sorted(v["x"] for v in vert
                        if v["y0"] <= topo + 0.2 * span and v["y1"] >= base_l - 0.2 * span
                        and v["h"] >= span * 0.9 and not eh_haste(v))
        barras_pauta.append({"sl": sidx, "xs": [round(b, 2) for b in barras],
                             "topo": round(topo, 2), "base": round(base_l, 2)})

        descansos = sorted((g for g in glifos if g["tipo"] == "pausa" and na_pauta(g, 1.2)),
                           key=lambda g: g["x"])
        pontos_pg = [g for g in glifos if g["tipo"] == "ponto" and na_pauta(g)]
        dur_de, dur_pausa = duracao_das(
            cabecas, descansos, vert, beams,
            [g for g in glifos if g["tipo"] == "bandeira" and na_pauta(g)],
            pontos_pg, barras, span / 4.0)
        if com_repeticoes:
            reps_pg = [g for g in glifos if g["tipo"] == "ponto_rep" and na_pauta(g, 1.2)]
            for rp in repeticoes_de(pontos_pg, reps_pg, barras, span / 4.0):
                repeticoes.append(dict(rp, sistema=sidx))

        # ---- casa cada acidente com a cabeca mais proxima a sua DIREITA.
        # Amarrar no sentido acidente->nota (e nao nota->acidente) da atribuicao 1:1
        # e tolera folga zero em x, que e o normal nas fontes Sonata.
        acc_de = {}
        for a in sorted(acidentes, key=lambda a: a["x"]):
            cand = [h for h in cabecas
                    if -0.35 * span < h["x0"] - a["x1"] < 1.6 * span
                    and abs(a["y"] - h["y"]) < span * 0.22
                    and id(h) not in acc_de]
            if cand:
                acc_de[id(min(cand, key=lambda h: h["x0"]))] = a["extra"]

        # ---- altura de cada cabeca, com acidente valendo ate o fim do compasso
        estado, i_barra = {}, 0
        notas, escritos = [], set()
        for h in cabecas:
            while i_barra < len(barras) and barras[i_barra] < h["x0"]:
                estado.clear()
                i_barra += 1
            idx = indice_diatonico(h["y"], linhas, topo_ref)
            letra = DIATONICAS[idx % 7]

            simbolo = acc_de.get(id(h))
            if simbolo:
                alt = '' if simbolo == 'n' else simbolo
                estado[idx] = alt
                escritos.add(len(notas))
            elif idx in estado:
                alt = estado[idx]
            else:
                alt = alt_armadura.get(letra, '')
            notas.append((h, nome(idx, alt, sistema), idx, alt, i_barra))

        # ---- ligadura de valor: a segunda cabeca nao ganha nome, e a primeira
        # recebe "_" e a duracao das duas somadas. Sem isso, uma nota so segurada
        # sai como tres ataques ("G G G") e ensina errado.
        lig, entra_lig, sai_lig = ligaduras_de(
            [c for c in caminhos
             if topo - 3 * span < (c["y0"] + c["y1"]) / 2 < base_l + 3 * span],
            notas, span / 4.0, descansos, escritos)
        # a cabeca ligada herda a alteracao da primeira (o acidente atravessa a barra)
        for j in sorted(lig):
            h, _, idx, _, cmp_ = notas[j]
            alt = notas[lig[j]][3]
            notas[j] = (h, nome(idx, alt, sistema), idx, alt, cmp_)
        segura = set(lig)
        somado = {}
        for j in sorted(lig):
            raiz = lig[j]
            while raiz in lig:
                raiz = lig[raiz]
            somado[raiz] = (somado.get(raiz, dur_de[id(notas[raiz][0])][0])
                            + dur_de[id(notas[j][0])][0])

        # ---- linha de base dos rotulos. O protocolo das mini partituras escreve o nome
        # EM CIMA, numa faixa so (o Manuel recusou embaixo, e embaixo e onde mora a letra
        # da musica). Mas em cima tambem mora a CIFRA: com ela em cima da nota, a faixa
        # subia ate encostar no sistema de cima e parecia ser dele. Por isso as DUAS
        # faixas sao calculadas aqui, e o lado e escolhido por pagina depois do laco
        # (`lado_dos_nomes`).
        corpo = max(span * CORPO_SPAN, 5.5)
        # Quanto, para cada lado da nota, o nome dela pode ocupar. 1,15 corpo: o segno do
        # Strasbourg fica a ~1,12 do primeiro nome de uma passagem rapida (o espalhamento
        # empurra esse nome para a esquerda) e tem de contar; a caixa "D" do Sambrass p.11
        # fica a ~1,2 de uma nota sozinha e nao pode contar. Margem estreita: o certo seria
        # medir a largura depois de espalhar.
        janelas = [((h["x0"] + h["x1"]) / 2 - 1.15 * corpo,
                    (h["x0"] + h["x1"]) / 2 + 1.15 * corpo) for h in cabecas]
        # so empurra a faixa o que esta EM CIMA (ou embaixo) de algum nome
        cobre = lambda x0, x1: any(x0 < b and x1 > a for a, b in janelas)

        # em cima: o que fica ate 1,5 pauta acima conta; mais alto e titulo, ou o
        # sistema de cima
        acima = max((s[-1] for s in sistemas if s[-1] < topo - span), default=pg.rect.y0)
        alto = max(topo - 0.45 * (topo - acima), topo - 1.5 * span)
        teto = topo - span * 0.25
        for h in cabecas:
            if h["y"] < topo:
                teto = min(teto, h["y"] - span * 0.32)
        for f in formas:
            if alto < f["y0"] < topo and cobre(f["x0"], f["x1"]):
                teto = min(teto, f["y0"])
        for t in textos:
            cy = (t["bbox"][1] + t["bbox"][3]) / 2
            if (alto < cy < topo and not RE_NOME_NOTA.match(t["txt"])
                    and cobre(t["bbox"][0], t["bbox"][2])):
                teto = min(teto, t["bbox"][1])
        for x0, y0, x1, y1 in simbolos:
            if alto < (y0 + y1) / 2 < topo and cobre(x0, x1):
                teto = min(teto, y0)
        # a base da letra fica um respiro acima da tinta; a descida do "g" nao conta
        y_cima = min(teto - corpo * 0.30, topo - span * 0.35)
        # Subir a faixa por causa de um obstaculo pode leva-la para cima de OUTRO, que
        # estava acima da zona (o segno logo acima do "2x on D.S."). Confere de novo.
        obst = ([(f["x0"], f["x1"], f["y0"], f["y1"]) for f in formas]
                + [(t["bbox"][0], t["bbox"][2], t["bbox"][1], t["bbox"][3]) for t in textos
                   if not RE_NOME_NOTA.match(t["txt"])]
                + [(x0, x1, y0, y1) for x0, y0, x1, y1 in simbolos])
        for _ in range(4):
            bate = [o for o in obst if o[3] < topo and o[2] < y_cima + corpo * 0.25
                    and o[3] > y_cima - corpo and cobre(o[0], o[1])]
            if not bate:
                break
            y_cima = min(o[2] for o in bate) - corpo * 0.30
        chao = acima + corpo * 1.2               # sem invadir o sistema de cima
        if y_cima < chao:
            y_cima = min(max(chao, teto - corpo * 0.30), topo - span * 0.35)

        # embaixo: logo abaixo da tinta deste sistema, so na metade de cima do vao (mais
        # abaixo ja e o proximo sistema; o colchete de casa 1a/2a fica ali)
        limite = min((s[0] for s in sistemas if s[0] > base_l + span), default=pg.rect.y1)
        fundo = base_l + 0.45 * (limite - base_l)
        piso = base_l + span * 0.25
        for h in cabecas:
            if h["y"] > base_l:
                piso = max(piso, h["y"] + span * 0.32)
        for f in formas:
            if base_l < f["y1"] < fundo:
                piso = max(piso, f["y1"])
        for t in textos:
            cy = (t["bbox"][1] + t["bbox"][3]) / 2
            # nome de nota ja impresso conta: e tinta, e o nosso nao pode cair em cima
            if base_l < cy < fundo:
                piso = max(piso, t["bbox"][3])
        y_baixo = max(piso + corpo * 1.15, base_l + span * 0.62)
        if y_baixo > limite - corpo * 0.35:
            y_baixo = max(limite - corpo * 0.35, base_l + span * 0.62)
        # A conta acima desce ate passar de TODA a tinta da metade de cima do vao. Quando
        # o PDF ja traz nomes em escada sobre o sistema de baixo, os degraus mais baixos
        # da escada caem nessa metade, e a faixa ia parar no meio deles (Negra ron).
        # Por isso: a primeira altura livre logo abaixo da tinta DESTE sistema.
        proprio = base_l + span * 0.62
        for h in cabecas:
            if h["y"] > base_l:
                proprio = max(proprio, h["y"] + span * 0.32 + corpo * 1.15)
        caixas = ([(f["x0"], f["x1"], f["y0"], f["y1"]) for f in formas]
                  + [(t["bbox"][0], t["bbox"][2], t["bbox"][1], t["bbox"][3]) for t in textos]
                  + [(x0, x1, y0, y1) for x0, y0, x1, y1 in simbolos])
        caixas = [c for c in caixas if c[3] > base_l and c[2] < limite and cobre(c[0], c[1])]
        # Sem altura livre (a escada ocupa o vao inteiro): a que bate em menos tinta; no
        # empate, a mais perto da propria pauta.
        # A tinta conta tambem pela pagina desenhada: no modo foto os numeros de pistao
        # do trompete nao entram na lista de formas, e a faixa caia em cima deles.
        meios = [(h["x0"] + h["x1"]) / 2 for h in cabecas]
        y, melhor = proprio, None
        while y <= max(y_baixo, proprio, base_l + 0.5 * (limite - base_l)):
            n = sum(c[2] < y + corpo * 0.25 and c[3] > y - corpo * 0.8 for c in caixas)
            n += sum(tinta(m - 0.6 * corpo, m + 0.6 * corpo, y - 0.75 * corpo,
                           y + 0.15 * corpo) for m in meios)
            if melhor is None or n < melhor[0]:
                melhor = (n, y)
            if n == 0:
                break
            y += corpo * 0.1
        y_baixo = melhor[1]
        faixas.append({"sistema": sidx, "cima": y_cima, "baixo": y_baixo,
                       "topo": topo, "base": base_l, "span": span, "corpo": corpo,
                       "acima": acima, "limite": limite,
                       "obst": [o for o in obst if o[3] < topo]})
        y_base = y_cima

        if com_pausas:
            i_barra = 0
            for g in descansos:
                while i_barra < len(barras) and barras[i_barra] < g["x0"]:
                    i_barra += 1
                pausas.append({"x": g["x"], "dur": dur_pausa[id(g)],
                               "sistema": sidx, "compasso": i_barra})

        pontas.append({"sistema": sidx, "entra": entra_lig, "sai": sai_lig,
                       "ini_escrito": 0 in escritos,
                       "i0": len(rotulos), "i1": len(rotulos) + len(notas) - 1})

        for ordem, (h, txt, idx, alt, cmp_) in enumerate(notas):
            d, gr = dur_de.get(id(h), (1, False))
            total = somado.get(ordem, d)
            # A cabeca que so CONTINUA o som fica no relatorio (o compasso precisa da
            # duracao dela) mas com texto vazio: nao e estampada.
            preso = ordem in segura
            # sem "_" de nota segurada: o protocolo das mini partituras escreve so o nome,
            # e a nota ligada que continua o som ja fica sem nome
            marca = ""
            rotulos.append({"x": (h["x0"] + h["x1"]) / 2, "y_base": y_base,
                            "y_nota": h["y"], "corpo": corpo, "ordem": ordem,
                            "texto": "" if preso else txt + marca,
                            "nome": txt, "ligada": preso, "dur_total": total,
                            "idx": idx, "alt": alt, "midi": midi_de(idx, alt),
                            "dur": d, "graca": gr,
                            "sistema": sidx, "compasso": cmp_,
                            "armadura": (len(alt_armadura)
                                         * (1 if '#' in alt_armadura.values() else -1)
                                         if alt_armadura else 0)})

        # Nomes de nota que JA existem na partitura (candidatos a remocao).
        # Exige alinhamento com uma cabeca de nota: cifra de acorde solta no comeco
        # do compasso ("F", "Bb") nao entra.
        xs_cabeca = [(h["x0"] + h["x1"]) / 2 for h in cabecas]
        for t in textos:
            cx = (t["bbox"][0] + t["bbox"][2]) / 2
            cy = (t["bbox"][1] + t["bbox"][3]) / 2
            if (topo - 5.0 * span < cy < base_l + 2.6 * span and cx > x_clave
                    and "Chord" not in t["fonte"] and RE_NOME_NOTA.match(t["txt"])
                    and any(abs(cx - xh) < 1.1 * span for xh in xs_cabeca)):
                existentes.append(t)

    # ---- costura a ligadura partida no fim do sistema: meio arco saindo da ultima
    # nota de uma pauta, meio arco chegando na primeira da pauta seguinte.
    for a, b in zip(pontas, pontas[1:]):
        if not (a["sai"] and b["entra"]) or a["i1"] < a["i0"] or b["i1"] < b["i0"]:
            continue
        fim, ini = rotulos[a["i1"]], rotulos[b["i0"]]
        if fim["idx"] != ini["idx"] or ini["ligada"]:
            continue
        if fim["alt"] != ini["alt"]:
            if b["ini_escrito"]:
                continue
            # o acidente atravessa a quebra de linha pela ligadura, e segue pela cadeia
            # de notas ligadas logo depois (a analise le o acidente delas)
            k = b["i0"]
            while k <= b["i1"] and (k == b["i0"] or rotulos[k]["ligada"]):
                rotulos[k]["alt"], rotulos[k]["nome"] = fim["alt"], fim["nome"]
                rotulos[k]["midi"] = midi_de(rotulos[k]["idx"], fim["alt"])
                k += 1
        ini["ligada"], ini["texto"] = True, ""
        fim["dur_total"] += ini["dur_total"]

    # ---- lado dos nomes, um so para a pagina inteira (misturar confunde a leitura)
    lado = lado_dos_nomes(faixas, rotulos)
    if lado == "baixo":
        y_de = {f["sistema"]: f["baixo"] for f in faixas}
        for r in rotulos:
            r["y_base"] = y_de[r["sistema"]]
            r["lado"] = "baixo"            # a 2a fileira, se houver, vai para baixo

    saida = [rotulos, existentes]
    if com_pausas:
        saida.append(pausas)
    if com_repeticoes:
        saida.append(repeticoes)
    if com_barras:
        saida.append(barras_pauta)
    return tuple(saida)


# ------------------------------------------------------------------- escrita
# Fonte dos nomes: DejaVu Sans, reduzida as letras usadas (licenca Bitstream Vera, ao
# lado). O protocolo das mini partituras usa Tahoma, que nao pode ser distribuida com o
# site; a DejaVu tem o mesmo desenho largo, sem serifa, e traz o sustenido e o bemol
# MUSICAIS — o "#" de teclado e pequeno e torto, e o Manuel recusou.
FONTE_NOMES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonte_nomes.ttf")
_fonte = None
RE_NOME_SIMB = re.compile(r"^(Do|Re|Mi|Fa|Sol|La|Si|[A-G])(#{1,2}|b{1,2})?$")


def _fonte_nomes():
    global _fonte
    if _fonte is None:
        _fonte = fitz.Font(fontfile=FONTE_NOMES)
    return _fonte


def com_simbolos(texto):
    """"Fa#" -> "Fa♯", "Sib" -> "Si♭". Texto que nao e nome de nota sai igual."""
    m = RE_NOME_SIMB.match(texto)
    if not m or not m.group(2):
        return texto
    return m.group(1) + m.group(2).replace("#", "\u266f").replace("b", "\u266d")


SIMB_ESCALA = 1.3       # o sustenido/bemol da DejaVu sai mais baixo e fino que a letra


def _partes(t):
    """"Fa♯" -> ("Fa", "♯"); sem simbolo, o resto vem vazio."""
    i = len(t)
    while i and t[i - 1] in "\u266f\u266d":
        i -= 1
    return t[:i], t[i:]


def _largura(fonte, t, c):
    base, simb = _partes(t)
    return (fonte.text_length(base, fontsize=c)
            + fonte.text_length(simb, fontsize=c * SIMB_ESCALA))


def _tinta_da_pagina(pg, dpi=72):
    """Funcao (x0, x1, y0, y1) -> ha tinta ali? Olha a pagina desenhada ANTES dos nomes,
    entao pega tudo o que esta impresso: numero de pistao, cifra, colchete, letra. A
    lista de formas do leitor nao serve aqui: no modo foto, numeros pequenos nao entram
    nela."""
    cache = {}

    def tem(x0, x1, y0, y1):
        if "px" not in cache:
            pm = pg.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
            cache["px"] = (pm.samples, pm.w, pm.h, dpi / 72.0)
        sm, w, h, k = cache["px"]
        a, b = max(int((x0 - pg.rect.x0) * k), 0), min(int((x1 - pg.rect.x0) * k) + 1, w)
        c, d = max(int((y0 - pg.rect.y0) * k), 0), min(int((y1 - pg.rect.y0) * k) + 1, h)
        escuros = sum(1 for yy in range(c, d) for v in sm[yy * w + a: yy * w + b] if v < 128)
        return escuros > 2
    return tem


def escrever(pg, rotulos, cor, desenhar=True):
    """Estampa os rotulos numa faixa por sistema, cada nome centrado na sua nota.

    Em partitura densa os nomes de notas vizinhas nao cabem lado a lado num tamanho
    legivel (Sambrass: metade dos pares so comportava letra de 1/3 da pauta). Encolher a
    letra deixou tudo minusculo; espalhar tirava o nome de cima da nota. O Manuel
    escolheu: letra fixa e, so onde bate no vizinho, uma 2a fileira (para longe da pauta:
    acima, com os nomes em cima; abaixo, com os nomes embaixo).

    Devolve onde cada nome FICOU: `[{x0, y, texto, corpo}]`. Com `desenhar=False` so
    calcula, sem tocar na pagina — e o que o editor usa para desenhar por cima da previa
    exatamente onde o PDF vai escrever, inclusive a 2a fileira.
    """
    fonte = _fonte_nomes()
    por_linha, postos = {}, []
    for r in rotulos:
        if r["texto"]:
            por_linha.setdefault(round(r["y_base"], 1), []).append(r)
    tinta = _tinta_da_pagina(pg)
    for r, fila, x0, _, c in (q for k in sorted(por_linha)
                              for q in _filas(por_linha[k], fonte, tinta)):
        t = com_simbolos(r["texto"])
        passo = 1.05 * c if r.get("lado") == "baixo" else -1.05 * c
        y = r["y_base"] + fila * passo
        if desenhar:
            base, simb = _partes(t)
            pg.insert_text((x0, y), base, fontname="nomes", fontfile=FONTE_NOMES,
                           fontsize=c, color=cor)
            if simb:
                # maior e com contorno (render_mode 2) para engrossar o traco
                pg.insert_text((x0 + fonte.text_length(base, fontsize=c), y), simb,
                               fontname="nomes", fontfile=FONTE_NOMES,
                               fontsize=c * SIMB_ESCALA, color=cor, fill=cor,
                               render_mode=2, border_width=0.03)
        postos.append({"x0": x0, "y": y, "texto": r["texto"], "corpo": r["corpo"],
                       "corpo_vis": c, "aperto": r.get("aperto"), "lado": r.get("lado"),
                       "x": r["x"], "y_base": r["y_base"]})
    return postos


def _desdobrar(ev, total, marcas, limite):
    """Repete os trechos entre `|:` e `:|`, devolvendo (eventos, total) na ordem tocada.

    O instante de cada marca e o da PRIMEIRA nota depois dela na leitura: a barra fica no
    fim do compasso, entao quem esta antes dela pertence ao trecho que se repete e quem
    esta depois e a continuacao. Ritornello sem `|:` correspondente volta ao inicio da
    musica, que e a convencao.

    Cada evento carrega `pg`/`sl`/`x` junto, entao a agulha volta sozinha para o comeco do
    trecho quando o audio volta — nao ha nada a sincronizar a mao.
    """
    if not marcas or not ev:
        return ev, total
    ordem = sorted(ev, key=lambda e: (e["s"], e["x"]))

    def instante(m):
        for e in ordem:
            if (e["s"], e["x"]) >= (m["s"], m["x"]):
                return e["t"]
        return total

    ms = sorted(({**m, "t": instante(m)} for m in marcas), key=lambda m: m["t"])
    trechos, cursor, ini = [], 0.0, 0.0
    for m in ms:
        if m["fecha"]:
            trechos.append((cursor, m["t"]))     # segue lendo ate a barra
            trechos.append((ini, m["t"]))        # e volta para o |:
            cursor = m["t"]
        if m["abre"]:
            trechos.append((cursor, m["t"]))
            cursor = ini = m["t"]
    trechos.append((cursor, total))

    saida, quando = [], 0.0
    for t0, t1 in trechos:
        if t1 - t0 <= 1e-6:
            continue
        for e in ev:
            if t0 - 1e-6 <= e["t"] < t1 - 1e-6:
                saida.append({**e, "t": round(quando + e["t"] - t0, 4)})
            if len(saida) >= limite:
                break
        quando += t1 - t0
        if len(saida) >= limite:
            break
    return saida, quando


def melodia(dados, limite=100000):
    """Sequencia tocavel: [{t, midi, d}] em tempos de seminima, na ordem de leitura.

    Cabecas no mesmo x sao um acorde: soam juntas e o tempo anda uma vez so. Pausa
    nao vira evento, so empurra o relogio. Apojatura recebe uma duracao simbolica —
    na pratica ela rouba tempo da nota seguinte, mas para ouvir a melodia basta ser
    rapida.

    Alem do tempo e da altura, cada evento leva ONDE a nota esta desenhada: `pg`
    (pagina), `sl` (pauta dentro da pagina) e `x` (ponto). Com `sistemas`, que da o
    topo e a base de cada pauta, isso e o bastante para acompanhar a musica com uma
    barra por cima da partitura.

    `compassos` da o retangulo de cada compasso, `[{pg, sl, x0, x1}]`, para destacar
    aquele que esta soando. As bordas sao as barras de compasso do nucleo; a primeira e a
    ultima nao existem como barra, entao viram a extensao das notas da pauta com uma folga.

    As REPETICOES sao desdobradas: `|:` e `:|` viram trecho repetido de verdade na
    sequencia, como quem toca faz. Sem isso o player atravessava o ritornello reto, e a
    musica que se ouvia nao era a que esta escrita. Depende do glifo do pontinho, entao
    nao vale no modo contorno — la simplesmente nao ha marca e a leitura sai linear.
    """
    doc = fitz.open(stream=dados, filetype="pdf")
    ev, t, base = [], 0.0, 0
    pautas_, compassos, marcas = [], [], []
    for pg in doc:
        col = coletar(pg, com_ritmo=True)
        rot, _, pausas, reps_p, barras_p = ler_notas(pg, "letras", com_pausas=True,
                                                     dados=col, com_repeticoes=True,
                                                     com_barras=True)
        # Topo e base de CADA pauta da pagina: e a altura em que a barra de reproducao
        # do site e desenhada. O endereco e (pagina, sistema LOCAL) e nao o `s` global,
        # porque o global pula a pauta sem nota e nao diz em que pagina a pauta esta.
        for sidx, linhas in enumerate(pautas(col[2], pg.rect.width, pg.rect.height)):
            pautas_.append({"pg": pg.number, "sl": sidx,
                            "topo": round(linhas[0], 2), "base": round(linhas[-1], 2)})
        itens = [{"x": r["x"], "s": r["sistema"], "midi": r["midi"],
                  "d": 0.125 if r["graca"] else r["dur_total"]}
                 for r in rot if not r["ligada"]]
        # a cabeca presa por ligadura nao e um ataque novo, mas o tempo dela tem de
        # passar: entra como "pausa" de duracao propria
        itens += [{"x": r["x"], "s": r["sistema"], "midi": None, "d": 0}
                  for r in rot if r["ligada"]]
        itens += [{"x": p["x"], "s": p["sistema"], "midi": None, "d": p["dur"]}
                  for p in pausas]
        itens.sort(key=lambda i: (i["s"], i["x"]))
        i = 0
        while i < len(itens) and len(ev) < limite:
            j = i
            while (j + 1 < len(itens) and itens[j + 1]["s"] == itens[i]["s"]
                   and abs(itens[j + 1]["x"] - itens[i]["x"]) < 1.0):
                j += 1
            grupo = itens[i:j + 1]
            passo = max(g["d"] for g in grupo) or 0.25
            for g in grupo:
                if g["midi"] is not None:
                    # `s` (sistema GLOBAL) e `x` viajam com o evento: e o que permite casar
                    # uma cifra, que so tem posicao na pagina, com o instante em que ela soa
                    ev.append({"t": round(t, 4), "midi": g["midi"],
                               "d": round(g["d"] or 0.25, 4),
                               "s": base + g["s"], "x": round(g["x"], 2),
                               "pg": pg.number, "sl": g["s"]})
            t += passo
            i = j + 1
        # a marca guarda a posicao de LEITURA (sistema global, x); o instante dela so da
        # para saber depois, quando a linha do tempo inteira estiver montada
        for rp in reps_p:
            marcas.append({"s": base + rp["sistema"], "x": rp["x"],
                           "abre": rp["abre"], "fecha": rp["fecha"]})
        for bp in barras_p:
            xs_n = [r["x"] for r in rot if r["sistema"] == bp["sl"]]
            xs_n += [q["x"] for q in pausas if q["sistema"] == bp["sl"]]
            if not xs_n:
                continue
            folga = 0.7 * max(1.0, bp["base"] - bp["topo"])
            lim = sorted({min(min(xs_n) - folga, *bp["xs"][:1] or [1e9]),
                          max(max(xs_n) + folga, *bp["xs"][-1:] or [-1e9]), *bp["xs"]})
            for a, b in zip(lim, lim[1:]):
                if b - a > folga:
                    compassos.append({"pg": pg.number, "sl": bp["sl"],
                                      "x0": round(a, 2), "x1": round(b, 2)})
        base += max((it["s"] for it in itens), default=-1) + 1
    doc.close()
    ev, t = _desdobrar(ev, t, marcas, limite)
    return {"notas": ev, "total": round(t, 4), "sistemas": pautas_,
            "compassos": compassos}


EXTS_IMAGEM = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic")


def e_imagem(dados):
    """Descobre pelo CABECALHO, nao pela extensao: o print vem de mil lugares."""
    if dados[:4] == b"%PDF":
        return False
    assinaturas = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF8", b"BM", b"II*\x00",
                   b"MM\x00*")
    if any(dados.startswith(a) for a in assinaturas):
        return True
    return dados[:4] == b"RIFF" and dados[8:12] == b"WEBP"


def imagem_para_pdf(dados, largura, altura):
    """Imagem -> PDF de uma pagina em escala 1:1, isto e, 1 pixel = 1 ponto.

    A escala 1:1 nao e detalhe: com ela as coordenadas em pixel que o modo bitmap devolve
    JA sao as coordenadas do PDF, e o `escrever()` estampa em cima sem conversao nenhuma.

    A pagina e montada a mao, com as dimensoes em PIXEL da imagem, em vez de usar
    `convert_to_pdf()`: aquele decide o tamanho por conta e o 1:1 deixa de valer.
    """
    pdf = fitz.open()
    pg = pdf.new_page(width=largura, height=altura)
    pg.insert_image(fitz.Rect(0, 0, largura, altura), stream=dados)
    return pdf


def previa_de(dados, pagina=0, dpi=96):
    """PNG de UMA pagina, sem nome nenhum — o fundo em que o editor desenha.

    Existe para o editor poder trocar de pagina sem reler o arquivo: ler e caro, rasterizar
    uma pagina nao. Em imagem o dpi e sempre 72, para manter 1 pixel = 1 ponto.
    """
    imagem = e_imagem(dados)
    if imagem:
        import bitmap
        px = bitmap.decodificar(dados)
        doc = imagem_para_pdf(dados, px.shape[1], px.shape[0])
        dpi = 72
    else:
        doc = fitz.open(stream=dados, filetype="pdf")
    n = max(0, min(int(pagina), doc.page_count - 1))
    png = doc[n].get_pixmap(dpi=dpi).tobytes("png")
    largura, altura = doc[n].rect.width, doc[n].rect.height
    doc.close()
    return png, {"pagina": n, "largura": round(largura, 2), "altura": round(altura, 2)}


def estampar_bytes(dados, rotulos, cor=(0, 0, 0), saida="pdf", dpi_saida=None,
                   dpi_previa=None):
    """Estampa rotulos JA DEFINIDOS — o caminho de volta do editor.

    `anotar_bytes(estampar=False)` devolve a lista de rotulos e a pagina limpa; o editor
    mexe nessa lista (corrige o texto, apaga, acrescenta) e manda de volta para ca. Nenhuma
    leitura acontece aqui: e so tinta sobre o arquivo original.

    Cada rotulo precisa de `pagina`, `x`, `y_base`, `corpo` e `texto`.
    """
    imagem = e_imagem(dados)
    if imagem:
        import bitmap
        px = bitmap.decodificar(dados)
        doc = imagem_para_pdf(dados, px.shape[1], px.shape[0])
    else:
        doc = fitz.open(stream=dados, filetype="pdf")
    total = 0
    for pg in doc:
        desta = [r for r in rotulos if int(r.get("pagina", 0)) == pg.number and r.get("texto")]
        escrever(pg, desta, cor)
        total += len(desta)
    if saida == "imagem":
        bytes_saida = doc[0].get_pixmap(dpi=dpi_saida or 72).tobytes("png")
    else:
        bytes_saida = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return bytes_saida, {"total": total,
                         "formato": "png" if saida == "imagem" else "pdf"}


DPI_PAUTA_EM_IMAGEM = 200


def ler_pagina_como_imagem(pg, sistema, dpi=DPI_PAUTA_EM_IMAGEM):
    """Le uma pagina de PDF pelos pixels e devolve os rotulos em pontos da propria pagina.

    Serve para o PDF em que a pauta foi colada como figura: nao ha simbolo de nota nem
    linha de pauta para ler, so a foto deles. A pagina vira imagem, passa pelo leitor de
    imagem, e as posicoes voltam de pixel para ponto, para o nome cair no PDF original.

    Devolve None quando o leitor de imagem nao esta disponivel, e lista vazia quando a
    pagina nao tem pauta. Com 150 dpi a leitura perde notas e inventa uma ao lado da
    clave; 200 foi o menor valor em que isso parou.
    """
    try:
        import bitmap
        if bitmap.cv2 is None:
            # o opencv pode ter sido carregado depois do primeiro import
            import cv2
            bitmap.cv2 = cv2
    except ImportError:
        return None
    pix = pg.get_pixmap(dpi=dpi, colorspace=fitz.csRGB)
    try:
        pre = bitmap.coletar_da_imagem(bitmap.imagem_de_pixmap(pix), com_ritmo=True)
    except bitmap.ImagemIlegivel:
        return []
    molde = fitz.open()
    pg_molde = molde.new_page(width=pix.width, height=pix.height)
    # a imagem vai junto para a pagina-molde: o leitor olha a tinta dela para nao pousar
    # os nomes em cima de numero de pistao, cifra ou letra
    pg_molde.insert_image(pg_molde.rect, pixmap=pix)
    rotulos, _ = ler_notas(pg_molde, sistema,
                           dados=pre)
    molde.close()
    k = 72.0 / dpi
    for r in rotulos:
        for campo in ("x", "y_base", "y_nota", "corpo"):
            r[campo] *= k
        # a pagina pode nao comecar em (0, 0)
        r["x"] += pg.rect.x0
        r["y_base"] += pg.rect.y0
        r["y_nota"] += pg.rect.y0
    return rotulos


def anotar_bytes(dados, sistema="letras", limpar=False, cor=(0, 0, 0), saida="pdf",
                 dpi_saida=None, estampar=True, dpi_previa=None, progresso=None,
                 parar_sem_leitor=False):
    """Anota um PDF **ou uma imagem** em memoria e devolve os bytes + um relatorio.

    `saida`: "pdf" (padrao) ou "imagem" — no segundo caso devolve PNG da primeira pagina,
    nas dimensoes da entrada quando a entrada foi imagem.

    Mesmo nucleo usado pela linha de comando; existe separado para a versao web, que nao
    tem sistema de arquivos.

    `progresso(feitas, total)`: chamada depois de cada pagina, para a interface mostrar o
    andamento. `parar_sem_leitor`: ao achar a primeira pagina que precisa do leitor de
    imagem (e ele nao esta carregado), para ali. Quem chama vai carregar o leitor e ler
    tudo de novo; ler o resto agora seria trabalho jogado fora (no Sambrass, 113 paginas).
    """
    imagem = e_imagem(dados)
    pixels = None
    if imagem:
        import bitmap
        pixels = bitmap.decodificar(dados)          # pixels ORIGINAIS, nao rasterizados
        doc = imagem_para_pdf(dados, pixels.shape[1], pixels.shape[0])
    else:
        doc = fitz.open(stream=dados, filetype="pdf")
    total, existentes_tot, limpos = 0, 0, 0
    por_pagina, avisos, editaveis = [], [], []
    metricas = {}
    paginas_em_imagem, falta_leitor = 0, False
    for pg in doc:
        pre = None
        if imagem:
            try:
                pre = bitmap.coletar_da_imagem(pixels, com_ritmo=True, metricas=metricas)
            except bitmap.ImagemIlegivel as e:
                avisos.append(str(e))
                por_pagina.append(0)
                continue
        rotulos, existentes = ler_notas(pg, sistema, dados=pre)
        if not imagem and not rotulos and pg.get_images():
            # nenhuma nota desenhada, mas ha figura na pagina: a pauta pode ser a figura
            lidos = ler_pagina_como_imagem(pg, sistema)
            if lidos is None:
                falta_leitor = True
                if parar_sem_leitor:
                    break
            elif lidos:
                rotulos, paginas_em_imagem = lidos, paginas_em_imagem + 1
        existentes_tot += len(existentes)
        if limpar:
            fam = collections.Counter(familia(t["txt"]) for t in existentes)
            dominante = fam.most_common(1)[0][0] if fam else None
            alvos = [t for t in existentes if familia(t["txt"]) == dominante]
            if len(alvos) >= 0.5 * max(len(rotulos), 1):
                for t in alvos:
                    c = t["corpo"]
                    pg.draw_rect(fitz.Rect(t["x0"] - 0.5, t["base_y"] - 0.80 * c,
                                           t["x1"] + 0.5, t["base_y"] + 0.10 * c),
                                 color=None, fill=(1, 1, 1), width=0)
                limpos += len(alvos)
        postos = escrever(pg, rotulos, cor, desenhar=estampar)
        # a lista que o editor recebe: ja com a posicao FINAL (2a fileira inclusa) e as
        # medidas da pagina, para o overlay cair no lugar certo por cima da previa
        for p in postos:
            editaveis.append({"pagina": pg.number, "x": round(p["x"], 2),
                              "y_base": round(p["y_base"], 2),
                              "corpo": round(p["corpo"], 2), "texto": p["texto"],
                              "corpo_vis": round(p["corpo_vis"], 2),
                              "aperto": p["aperto"], "lado": p["lado"],
                              "x0": round(p["x0"], 2), "y": round(p["y"], 2)})
        total += len(rotulos)
        por_pagina.append(len(rotulos))
        if progresso is not None:
            progresso(pg.number + 1, len(doc))
    paginas = [{"largura": round(p.rect.width, 2), "altura": round(p.rect.height, 2)}
               for p in doc]
    if saida == "imagem":
        # dpi 72 mantem 1 pixel = 1 ponto, ou seja, devolve no tamanho que entrou
        bytes_saida = doc[0].get_pixmap(dpi=dpi_saida or 72).tobytes("png")
    else:
        bytes_saida = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return bytes_saida, {"total": total, "por_pagina": por_pagina,
                         "existentes": existentes_tot, "limpos": limpos,
                         "modo": "imagem" if imagem else "pdf",
                         "formato": "png" if saida == "imagem" else "pdf",
                         "avisos": avisos, "rotulos": editaveis, "paginas": paginas,
                         "imagem_info": metricas or None,
                         # paginas de PDF lidas pelos pixels, por terem a pauta em figura
                         "paginas_em_imagem": paginas_em_imagem,
                         # ha pagina assim, mas o leitor de imagem nao esta carregado:
                         # quem chamou carrega e chama de novo
                         "falta_leitor_de_imagem": falta_leitor,
                         # em imagem nao existe span de texto: sem cifra, sem tom, sem
                         # escala sugerida. A interface tem de dizer isso.
                         "tem_analise": not imagem and not paginas_em_imagem}


def main():
    ap = argparse.ArgumentParser(
        description="Escreve o nome das notas embaixo da pauta, no arquivo original "
                    "(PDF ou imagem).")
    ap.add_argument("pdf", help="PDF ou imagem (jpg, png, print de celular)")
    ap.add_argument("-o", "--out", default=None, help="saida (default: <nome>_notas.<ext>)")
    ap.add_argument("--sistema", choices=["letras", "dore"], default="letras",
                    help="letras = C D E F G A B (default) | dore = Do Re Mi Fa Sol La Si")
    ap.add_argument("--limpar", action="store_true",
                    help="apaga os nomes de nota que ja existem na partitura")
    ap.add_argument("--cor", default="0,0,0", help="cor R,G,B em 0-1 (default preto)")
    ap.add_argument("--formato", choices=["pdf", "imagem"], default=None,
                    help="formato da saida (default: o mesmo da entrada)")
    ap.add_argument("--html", action="store_true",
                    help="em vez do PDF anotado, gera um HTML que abre sozinho, toca a "
                         "musica destacando a nota e deixa corrigir os nomes")
    ap.add_argument("--bpm", type=int, default=90,
                    help="andamento inicial do --html (default 90; a partitura nao diz "
                         "o andamento, entao e chute com ajuste na propria pagina)")
    a = ap.parse_args()

    cor = tuple(float(v) for v in a.cor.split(","))

    with open(a.pdf, "rb") as fp:
        bruto = fp.read()

    # --html sai ANTES do caminho normal: nao gera PDF nenhum, e um arquivo so.
    if a.html:
        import player_html
        saida = a.out or os.path.splitext(a.pdf)[0] + ".html"
        doc = player_html.html_de(bruto, os.path.basename(a.pdf), a.bpm)
        with open(saida, "w", encoding="utf-8") as fp:
            fp.write(doc)
        print("%s (%.0f KB)" % (saida, len(doc) / 1024))
        return 0

    # IMAGEM (ou saida em imagem pedida): passa pelo mesmo caminho que a web usa, que ja
    # cobre os dois formatos. O caminho de PDF abaixo fica intacto de proposito — e o que
    # esta em 99,51% e tem as mensagens por pagina e as travas do --limpar.
    entrada_imagem = e_imagem(bruto)
    pauta_em_figura = False
    if not entrada_imagem:
        # PDF em que nenhuma pagina tem nota desenhada, mas ha figura: a pauta e a figura
        with fitz.open(a.pdf) as sonda:
            pauta_em_figura = (any(pg.get_images() for pg in sonda)
                               and not any(ler_notas(pg, a.sistema)[0] for pg in sonda))
    if entrada_imagem or a.formato == "imagem" or pauta_em_figura:
        formato = a.formato or ("imagem" if entrada_imagem else "pdf")
        bytes_saida, rel = anotar_bytes(bruto, a.sistema, a.limpar, cor, saida=formato)
        ext = ".png" if formato == "imagem" else ".pdf"
        destino = a.out or os.path.splitext(a.pdf)[0] + "_notas" + ext
        with open(destino, "wb") as fp:
            fp.write(bytes_saida)
        for aviso in rel["avisos"]:
            print(f"  [aviso] {aviso}")
        print(f"{rel['total']} notas anotadas ({rel['modo']}) -> {destino}")
        if rel["paginas_em_imagem"]:
            print(f"  [nota] {rel['paginas_em_imagem']} paginas tinham a pauta em figura e "
                  "foram lidas pelos pixels: sem cifra, tom ou escala sugerida.")
        if rel["modo"] == "imagem":
            print("  [nota] em imagem nao ha texto: sem cifra, tom ou escala sugerida.")
        if rel["total"] == 0:
            print("[erro] nenhuma nota encontrada. Se for print, confira se a partitura "
                  "esta grande na tela: preciso de ~10 pixels por espaco de pauta.",
                  file=sys.stderr)
            return 1
        return 0

    saida = a.out or os.path.splitext(a.pdf)[0] + "_notas.pdf"
    doc = fitz.open(a.pdf)
    total, achados_existentes, limpos = 0, 0, 0
    for pg in doc:
        rotulos, existentes = ler_notas(pg, a.sistema)
        achados_existentes += len(existentes)
        if a.limpar:
            # Duas travas para nao apagar cifra de acorde por engano:
            #  1) so limpa se houver nome para pelo menos metade das notas;
            #  2) so apaga a familia dominante — se a anotacao esta em Do-Re-Mi,
            #     um "F" solto na pagina e cifra e fica onde esta.
            fam = collections.Counter(familia(t["txt"]) for t in existentes)
            dominante = fam.most_common(1)[0][0] if fam else None
            alvos = [t for t in existentes if familia(t["txt"]) == dominante]
            if len(alvos) < 0.5 * max(len(rotulos), 1):
                print(f"  pagina {pg.number + 1}: --limpar ignorado "
                      f"({len(alvos)} nomes p/ {len(rotulos)} notas: parece cifra, nao anotacao)")
            else:
                existentes = alvos
                # Tarja branca justa a tinta. O bbox do span tem altura de linha inteira;
                # usar ele cortaria ligaduras que passam por cima da pauta.
                for t in existentes:
                    c = t["corpo"]
                    pg.draw_rect(fitz.Rect(t["x0"] - 0.5, t["base_y"] - 0.80 * c,
                                           t["x1"] + 0.5, t["base_y"] + 0.10 * c),
                                 color=None, fill=(1, 1, 1), width=0)
                limpos += len(existentes)
        escrever(pg, rotulos, cor)
        total += len(rotulos)
        print(f"  pagina {pg.number + 1}: {len(rotulos)} notas")

    if limpos:
        print(f"[limpar] {limpos} nomes antigos cobertos")
    if achados_existentes and not a.limpar:
        print(f"\n[aviso] a partitura ja tem {achados_existentes} nomes de nota escritos. "
              f"Use --limpar para apagar os antigos.")
    doc.save(saida, garbage=3, deflate=True)
    print(f"\n{total} notas anotadas -> {saida}")
    if total == 0:
        print("[erro] nenhuma nota encontrada: o PDF provavelmente e um scan (imagem), "
              "nao um export vetorial do MuseScore.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
