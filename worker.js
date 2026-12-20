// O Python (Pyodide) roda AQUI, numa thread separada da pagina. Antes ele rodava na
// thread da pagina, e enquanto lia um arquivo longo a pagina congelava inteira: medido
// com o Sambrass (113 paginas), 204 segundos sem responder a toque nem desenhar nada.
//
// A pagina conversa com este arquivo por mensagens. Cada pedido leva um `id`; a resposta
// volta com o mesmo `id`. Pedidos:
//   iniciar   {v}                   carrega Pyodide + PyMuPDF e os .py do site
//   imagem    {v}                   carrega o opencv e o banco de templates (sob demanda)
//   gravar    {caminho, bytes}      grava um arquivo no disco virtual do Python
//   apagar    {caminho}
//   rodar     {codigo, globais}     poe as variaveis, roda o codigo, devolve o resultado
// Durante `rodar`, o Python pode chamar `_progresso(feitas, total)`, que vira uma
// mensagem {tipo: "progresso"} para a pagina mostrar o andamento.

const CDN = "https://cdn.jsdelivr.net/pyodide/v0.28.3/full/";
let py = null;

const progresso = (feitas, total) => postMessage({ tipo: "progresso", feitas, total });

// junta os ArrayBuffer da resposta para TRANSFERIR em vez de copiar: o PDF do Sambrass
// tem 17 MB, e copiar isso entre as threads tambem trava
function buffers(v, out = []) {
  if (v instanceof Uint8Array) out.push(v.buffer);
  else if (Array.isArray(v)) v.forEach(x => buffers(x, out));
  // o mesmo buffer duas vezes na lista de transferencia da DataCloneError (dois b"" do
  // Python podem virar o mesmo objeto)
  return [...new Set(out)];
}

const ops = {
  async iniciar({ v }) {
    const { loadPyodide } = await import(CDN + "pyodide.mjs");
    py = await loadPyodide({ indexURL: CDN });
    await py.loadPackage("pymupdf");
    // os dois .js entram no FS do Pyodide junto: o player_html.py os EMBUTE no arquivo
    // gerado, e no navegador ele nao tem outro jeito de ler um irmao do lado
    for (const arq of ["anotar_partitura.py", "analise.py", "bitmap.py",
                       "player_html.py", "sax.js", "player_js.js"]) {
      py.FS.writeFile("/" + arq, await (await fetch(arq + v)).text());
    }
    // fonte dos nomes (DejaVu Sans recortada, com sustenido e bemol): binario, por isso
    // sem .text(); o anotar_partitura.py procura ela ao lado dele, em "/"
    py.FS.writeFile("/fonte_nomes.ttf",
                    new Uint8Array(await (await fetch("fonte_nomes.ttf" + v)).arrayBuffer()));
    py.runPython("import sys; sys.path.insert(0, '/')\nimport anotar_partitura, analise");
    py.globals.set("_progresso", progresso);
  },
  async imagem({ v }) {
    await py.loadPackage("opencv-python");
    py.FS.writeFile("/templates_bitmap.json",
                    await (await fetch("templates_bitmap.json" + v)).text());
    py.runPython("import bitmap; bitmap.carregar_banco('/templates_bitmap.json')");
  },
  gravar({ caminho, bytes }) { py.FS.writeFile(caminho, bytes); },
  apagar({ caminho }) { try { py.FS.unlink(caminho); } catch (e) {} },
  rodar({ codigo, globais }) {
    for (const [k, val] of Object.entries(globais || {})) py.globals.set(k, val);
    let r = py.runPython(codigo);
    if (r && typeof r.toJs === "function") {
      const js = r.toJs({ create_proxies: false });
      r.destroy?.();
      r = js;
    }
    return r;
  },
};

onmessage = async (ev) => {
  const { id, op, ...args } = ev.data;
  try {
    const valor = await ops[op](args);
    postMessage({ id, valor }, buffers(valor));
  } catch (e) {
    postMessage({ id, erro: String(e && e.message || e) });
  }
};
