'use strict';

(function () {
  // ── State ────────────────────────────────────────────────────────────────
  let prices            = [];   // float[]
  let priceSrc          = [];   // paralelo a prices: grupo do acervo (M2) de onde veio o preço, ou null
  let screenshots       = [];   // {id, type:'existing'|'new', path?:string, dataUrl?:string}
  let ssIdx             = 0;
  let currentMetodologia = 'M1';

  // ── Elementos ────────────────────────────────────────────────────────────
  const form        = document.getElementById('form-avaliar');
  if (!form) return;

  const priceInput    = document.getElementById('price-input');
  const btnAddPrice   = document.getElementById('btn-add-price');
  const pricesList    = document.getElementById('prices-list');
  const avgInput      = document.getElementById('avg-input');
  const avgDiffWarn   = document.getElementById('avg-diff-warn');
  const btnResetAvg   = document.getElementById('btn-reset-avg');
  const pricesJson    = document.getElementById('prices_json');
  const existingJson  = document.getElementById('existing_screenshots');
  const dropZone      = document.getElementById('drop-zone');
  const fileInput     = document.getElementById('file-input');
  const ssGrid        = document.getElementById('screenshots-grid');
  const sectionPrices      = document.getElementById('section-prices');
  const sectionIpca        = document.getElementById('section-ipca');
  const sectionSearch      = document.getElementById('section-search-links');
  const sectionScreenshots = document.getElementById('section-screenshots');
  const sectionReferencia  = document.getElementById('section-referencia');
  const labelPrices        = document.getElementById('label-prices');
  const labelAvgCtx        = document.getElementById('label-avg-context');
  const ipcaInput          = document.getElementById('ipca-input');
  const ipcaStatus         = document.getElementById('ipca-status');
  const btnFetchIpca       = document.getElementById('btn-fetch-ipca');

  // ── Utilidades ───────────────────────────────────────────────────────────
  function parseBRL(s) {
    return parseFloat(s.replace(/\./g, '').replace(',', '.'));
  }

  function formatBRL(n) {
    return n.toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  // ── Metodologia ──────────────────────────────────────────────────────────

  function switchMetodologia(m) {
    currentMetodologia = m;
    const isM3 = m === 'M3';
    const isM2 = m === 'M2';

    if (sectionPrices)      sectionPrices.classList.toggle('d-none', isM3);
    if (sectionIpca)        sectionIpca.classList.toggle('d-none', !isM3);
    if (sectionSearch)      sectionSearch.classList.toggle('d-none', isM3 || isM2);
    // M2: sem prints e referência fixa (bem novo equivalente)
    if (sectionScreenshots) sectionScreenshots.classList.toggle('d-none', isM3 || isM2);
    if (sectionReferencia)  sectionReferencia.classList.toggle('d-none', isM3 || isM2);
    const refM2 = document.getElementById('referencia-m2');
    if (refM2) refM2.classList.toggle('d-none', !isM2);
    renderAcervoUsados();

    if (labelPrices) labelPrices.textContent = isM2 ? 'Preços no acervo' : 'Preços encontrados';
    if (labelAvgCtx) labelAvgCtx.textContent = isM3
      ? '(corrigido pelo IPCA; somente leitura)'
      : '(média calculada; editável)';

    if (avgInput) {
      avgInput.readOnly = isM3;
      avgInput.classList.toggle('text-info',    isM3);
      avgInput.classList.toggle('text-success', !isM3);
    }
    if (btnResetAvg) btnResetAvg.classList.toggle('d-none', isM3);
    if (avgDiffWarn && isM3) avgDiffWarn.classList.add('d-none');

    if (sectionAcervo) sectionAcervo.classList.toggle('d-none', !isM2);
    if (isM2 && !acervoCarregado) carregarAcervo();

    if (isM3) updateIPCAValor();
  }

  // ── M2: bens recentes do acervo (SIGMAS) ─────────────────────────────────
  const sectionAcervo = document.getElementById('section-acervo');
  const acervoStatus  = document.getElementById('acervo-status');
  const acervoTabela  = document.getElementById('acervo-tabela');
  let acervoCarregado = false;
  let acervoItens     = [];

  function celula(tr, texto, cls) {
    const td = document.createElement('td');
    td.textContent = texto == null ? '' : texto;
    if (cls) td.className = cls;
    tr.appendChild(td);
    return td;
  }

  function renderAcervo(dados) {
    // Bens iguais (material, ND, marca, modelo e valor) vêm agrupados pela API
    acervoItens = dados.grupos || [];
    acervoTabela.innerHTML = '';
    const periodo = `tombados a partir de ${dados.tombamento_de}`;
    if (dados.criterio === 'nenhum') {
      acervoStatus.className = 'small mb-2 text-warning';
      acervoStatus.textContent = `Nenhum bem com o mesmo nome de material ${periodo}.`;
      return;
    }
    const resumo = `${dados.total} bem(ns) em ${acervoItens.length} grupo(s) de bens iguais`;
    if (dados.criterio === 'exato') {
      acervoStatus.className = 'small mb-2 text-success';
      acervoStatus.textContent = `${resumo}, com o mesmo nome de material, marca e modelo, ${periodo}.`;
    } else {
      acervoStatus.className = 'small mb-2 text-warning';
      acervoStatus.textContent = `Sem correspondência exata de marca e modelo. ${resumo} com o mesmo nome de material, ${periodo}.`;
    }
    const tabela = document.createElement('table');
    tabela.className = 'table table-sm table-hover align-middle mb-0 small';
    tabela.innerHTML = '<thead class="table-light"><tr><th>NRP</th><th class="text-end">Qtd.</th><th>Material</th>' +
      '<th>Marca</th><th>Modelo</th><th>ND</th><th>Tombamento</th><th class="text-end">Valor de aquisição</th><th></th></tr></thead>';
    const tbody = document.createElement('tbody');
    acervoItens.forEach(function (g, i) {
      const tr = document.createElement('tr');
      const nrps = g.nrps || [];
      const tdNrp = celula(tr, nrps.length === 1 ? nrps[0] : `${nrps[0]} e outros`, 'font-monospace text-nowrap');
      if (nrps.length > 1) {
        tdNrp.title = 'NRPs: ' + nrps.join(', ') + (g.quantidade > nrps.length ? ` … (+${g.quantidade - nrps.length})` : '');
        tdNrp.style.cursor = 'help';
      }
      celula(tr, g.quantidade, 'text-end');
      celula(tr, g.material);
      celula(tr, g.marca);
      celula(tr, g.modelo);
      celula(tr, g.natureza_despesa, 'font-monospace');
      celula(tr, g.tombamento_mais_antigo && g.tombamento_mais_antigo !== g.tombamento_mais_recente
        ? `${g.tombamento_mais_antigo} a ${g.tombamento_mais_recente}` : g.tombamento_mais_recente, 'text-nowrap');
      celula(tr, g.valor_historico != null ? 'R$ ' + formatBRL(g.valor_historico) : '—', 'text-end text-nowrap');
      const td = celula(tr, '', 'text-end');
      if (g.valor_historico != null) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn btn-outline-primary btn-sm py-0';
        btn.dataset.acervoIdx = i;
        btn.title = 'Adicionar este valor aos preços';
        btn.innerHTML = '<i class="bi bi-plus-lg"></i> Usar';
        td.appendChild(btn);
      }
      tbody.appendChild(tr);
    });
    tabela.appendChild(tbody);
    acervoTabela.appendChild(tabela);
  }

  // Lista, abaixo dos preços, dos bens do acervo usados (vai para o relatório)
  function renderAcervoUsados() {
    const box = document.getElementById('acervo-usados');
    if (!box) return;
    const usados = priceSrc.filter(Boolean);
    box.innerHTML = '';
    box.classList.toggle('d-none', currentMetodologia !== 'M2' || usados.length === 0);
    if (!usados.length) return;
    const titulo = document.createElement('div');
    titulo.className = 'fw-semibold mb-1';
    titulo.textContent = 'Bens do acervo usados (vão para o relatório):';
    box.appendChild(titulo);
    usados.forEach(function (a) {
      const div = document.createElement('div');
      const extra = a.quantidade > 1 ? ` (+${a.quantidade - 1} iguais)` : '';
      div.textContent = `NRP ${a.nrp}${extra} · ${a.material || ''} · ${[a.marca, a.modelo].filter(Boolean).join(' ')}` +
        ` · ND ${a.natureza_despesa || '—'} · tombado em ${a.tombamento_ate || '—'} · R$ ${formatBRL(Number(a.valor))}`;
      box.appendChild(div);
    });
  }

  async function carregarAcervo() {
    if (!sectionAcervo) return;
    acervoCarregado = true;
    acervoTabela.innerHTML = '';
    acervoStatus.className = 'small mb-2 text-muted';
    acervoStatus.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status"></span>Consultando o SIGMAS… (a primeira consulta após reiniciar a API pode levar até 1 minuto)';
    try {
      const resp = await fetch('/api/acervo/' + sectionAcervo.dataset.assetId);
      const dados = await resp.json();
      if (!resp.ok || dados.error) throw new Error(dados.error || ('erro ' + resp.status));
      renderAcervo(dados);
    } catch (err) {
      acervoCarregado = false;
      acervoStatus.className = 'small mb-2 text-danger';
      acervoStatus.textContent = 'Não foi possível consultar o acervo: ' + err.message;
    }
  }

  if (sectionAcervo) {
    document.getElementById('btn-acervo-recarregar').addEventListener('click', carregarAcervo);
    acervoTabela.addEventListener('click', function (e) {
      const btn = e.target.closest('[data-acervo-idx]');
      if (!btn) return;
      const b = acervoItens[parseInt(btn.dataset.acervoIdx)];
      if (!b || b.valor_historico == null) return;
      prices.push(Number(b.valor_historico));
      priceSrc.push({
        nrp: (b.nrps || [])[0], quantidade: b.quantidade, nrps: b.nrps || [],
        material: b.material, marca: b.marca, modelo: b.modelo,
        natureza_despesa: b.natureza_despesa, valor: Number(b.valor_historico),
        tombamento_de: b.tombamento_mais_antigo, tombamento_ate: b.tombamento_mais_recente,
      });
      renderPrices();
      btn.disabled = true;
      btn.innerHTML = '<i class="bi bi-check-lg"></i> Usado';
    });
  }

  function updateIPCAValor() {
    if (!ipcaInput || !avgInput || !sectionIpca) return;
    const ipca  = parseBRL(ipcaInput.value.trim());
    const vcStr = sectionIpca.dataset.vc;
    const vc    = vcStr ? parseFloat(vcStr) : null;
    if (isNaN(ipca) || !vc) { avgInput.value = ''; return; }
    avgInput.value = formatBRL(vc * (1 + ipca / 100));
  }

  async function fetchIPCA() {
    if (!sectionIpca || !ipcaStatus) return;
    const tomb = sectionIpca.dataset.tombamento || '';
    if (!tomb) return;
    ipcaStatus.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status"></span>Buscando…';
    ipcaStatus.className = 'form-text text-muted';
    try {
      const resp = await fetch('/api/ipca?data_inicio=' + encodeURIComponent(tomb));
      const data = await resp.json();
      if (data.error) throw new Error(data.error);
      if (ipcaInput) ipcaInput.value = formatBRL(data.acumulado);
      updateIPCAValor();
      ipcaStatus.textContent = `IPCA acumulado de ${tomb} até hoje: ${formatBRL(data.acumulado)}%`;
      ipcaStatus.className = 'form-text text-success';
    } catch (err) {
      ipcaStatus.textContent = 'Erro ao buscar IPCA: ' + err.message;
      ipcaStatus.className = 'form-text text-danger';
    }
  }

  // Listeners de metodologia
  document.querySelectorAll('input[name="metodologia"]').forEach(function (radio) {
    radio.addEventListener('change', function () { switchMetodologia(this.value); });
  });

  if (ipcaInput) {
    ipcaInput.addEventListener('input', updateIPCAValor);
    ipcaInput.addEventListener('blur', function () {
      const n = parseBRL(this.value.trim());
      if (!isNaN(n) && this.value.trim()) this.value = formatBRL(n);
      updateIPCAValor();
    });
  }
  if (btnFetchIpca) btnFetchIpca.addEventListener('click', fetchIPCA);

  // Botões de pesquisa com IA: copia o prompt para a área de transferência
  document.querySelectorAll('.btn-ai-search').forEach(function (btn) {
    btn.addEventListener('click', function () {
      const prompt = this.dataset.aiPrompt;
      if (!prompt || !navigator.clipboard) return;
      navigator.clipboard.writeText(prompt).then(() => {
        const original = this.innerHTML;
        this.innerHTML = '<i class="bi bi-clipboard-check me-1"></i> Prompt copiado!';
        setTimeout(() => { this.innerHTML = original; }, 1500);
      }).catch(() => {});
    });
  });

  // ── Valor de mercado (editável) ──────────────────────────────────────────
  let calcAvg = null;  // média calculada pelos preços

  function calcAvgFromPrices() {
    return prices.length ? prices.reduce((a, b) => a + b, 0) / prices.length : null;
  }

  function updateAvgInput(forceCalc) {
    calcAvg = calcAvgFromPrices();
    if (forceCalc || avgInput.dataset.manual !== '1') {
      avgInput.value = calcAvg !== null ? formatBRL(calcAvg) : '';
      avgInput.dataset.manual = '0';
    }
    checkAvgDiff();
  }

  function checkAvgDiff() {
    if (!avgDiffWarn) return;
    if (calcAvg === null || avgInput.dataset.manual !== '1') {
      avgDiffWarn.classList.add('d-none');
      return;
    }
    const cur = parseBRL(avgInput.value);
    const differs = !isNaN(cur) && Math.abs(cur - calcAvg) > 0.01;
    avgDiffWarn.classList.toggle('d-none', !differs);
  }

  if (avgInput) {
    avgInput.addEventListener('input', function () {
      this.dataset.manual = '1';
      checkAvgDiff();
    });
    avgInput.addEventListener('blur', function () {
      const n = parseBRL(this.value.trim());
      if (!isNaN(n) && n > 0) this.value = formatBRL(n);
    });
  }

  if (btnResetAvg) {
    btnResetAvg.addEventListener('click', function () {
      if (avgInput) {
        avgInput.dataset.manual = '0';
        updateAvgInput(true);
      }
    });
  }

  // ── Preços ───────────────────────────────────────────────────────────────
  function renderPrices() {
    pricesJson.value = JSON.stringify(prices);
    renderAcervoUsados();

    pricesList.innerHTML = prices.map((p, i) =>
      `<span class="badge bg-primary d-inline-flex align-items-center gap-1 px-2 py-1 fs-6">
        R$ ${formatBRL(p)}
        <button type="button" class="btn-close btn-close-white ms-1"
                style="font-size:.6em" data-rm-price="${i}" aria-label="Remover"></button>
      </span>`
    ).join('');

    updateAvgInput(false);
  }

  pricesList.addEventListener('click', function (e) {
    const btn = e.target.closest('[data-rm-price]');
    if (!btn) return;
    const i = parseInt(btn.dataset.rmPrice);
    prices.splice(i, 1);
    priceSrc.splice(i, 1);
    renderPrices();
  });

  function addPrice() {
    const raw = priceInput.value.trim();
    if (!raw) return;
    const n = parseBRL(raw);
    if (isNaN(n) || n < 0) { priceInput.classList.add('is-invalid'); return; }
    priceInput.classList.remove('is-invalid');
    prices.push(n);
    priceSrc.push(null);
    renderPrices();
    priceInput.value = '';
    priceInput.focus();
  }

  btnAddPrice.addEventListener('click', addPrice);
  priceInput.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); addPrice(); } });
  priceInput.addEventListener('blur', function () {
    const n = parseBRL(this.value.trim());
    if (!isNaN(n) && this.value.trim()) this.value = formatBRL(n);
  });

  // ── Screenshots ──────────────────────────────────────────────────────────
  function renderScreenshots() {
    ssGrid.innerHTML = screenshots.map(s => {
      const src = s.type === 'existing' ? `/screenshots/${s.path}` : s.dataUrl;
      return `<div class="position-relative" data-ss="${s.id}">
        <img src="${src}" class="rounded border" data-open-ss="${s.id}"
             style="width:130px;height:95px;object-fit:cover;object-position:top;cursor:zoom-in"
             title="Clique para ampliar">
        <button type="button" class="btn btn-danger position-absolute top-0 end-0
                d-flex align-items-center justify-content-center p-0 lh-1"
                style="width:22px;height:22px;font-size:.75rem;border-radius:0 4px 0 4px"
                data-rm-ss="${s.id}" aria-label="Remover print">
          <i class="bi bi-x"></i>
        </button>
        <button type="button" class="btn btn-light border position-absolute bottom-0 start-0
                d-flex align-items-center justify-content-center p-0 lh-1"
                style="width:24px;height:24px;font-size:.8rem;border-radius:0 4px 0 4px"
                data-crop-ss="${s.id}" title="Recortar print" aria-label="Recortar print">
          <i class="bi bi-crop"></i>
        </button>
      </div>`;
    }).join('');

    existingJson.value = JSON.stringify(
      screenshots.filter(s => s.type === 'existing').map(s => s.path)
    );

    form.querySelectorAll('[name^="screenshot_data_"], [name^="screenshot_faixa_"]').forEach(el => el.remove());
    screenshots.filter(s => s.type === 'new').forEach((s, i) => {
      const inp = document.createElement('input');
      inp.type = 'hidden';
      inp.name = `screenshot_data_${i}`;
      inp.value = s.dataUrl;
      form.appendChild(inp);
      if (s.faixa) {
        // Altura da faixa com data/link (prints capturados pelo link): vai no nome do
        // arquivo, para o recorte preservá-la também depois de salvo
        const f = document.createElement('input');
        f.type = 'hidden';
        f.name = `screenshot_faixa_${i}`;
        f.value = s.faixa;
        form.appendChild(f);
      }
    });
  }

  ssGrid.addEventListener('click', function (e) {
    const cropBtn = e.target.closest('[data-crop-ss]');
    if (cropBtn) { abrirRecorte(parseInt(cropBtn.dataset.cropSs)); return; }
    const img = e.target.closest('[data-open-ss]');
    if (img) {
      const s = screenshots.find(x => x.id === parseInt(img.dataset.openSs));
      if (!s) return;
      if (s.type === 'existing') { window.open(`/screenshots/${s.path}`, '_blank'); return; }
      // Navegadores bloqueiam abrir "data:" em nova aba: converte para blob
      fetch(s.dataUrl).then(r => r.blob()).then(b => window.open(URL.createObjectURL(b), '_blank'));
      return;
    }
    const btn = e.target.closest('[data-rm-ss]');
    if (!btn) return;
    screenshots = screenshots.filter(s => s.id !== parseInt(btn.dataset.rmSs));
    renderScreenshots();
  });

  function compressAndAdd(file) {
    if (!file || !file.type.startsWith('image/')) return;
    const reader = new FileReader();
    reader.onload = function (e) {
      const img = new Image();
      img.onload = function () {
        const MAX_W = 1280;
        let w = img.width, h = img.height;
        if (w > MAX_W) { h = Math.round(h * MAX_W / w); w = MAX_W; }
        const canvas = document.createElement('canvas');
        canvas.width = w; canvas.height = h;
        canvas.getContext('2d').drawImage(img, 0, 0, w, h);
        screenshots.push({ id: ++ssIdx, type: 'new', dataUrl: canvas.toDataURL('image/jpeg', 0.85) });
        renderScreenshots();
      };
      img.src = e.target.result;
    };
    reader.readAsDataURL(file);
  }

  dropZone.addEventListener('dragover',  e => { e.preventDefault(); dropZone.classList.add('drag-over'); });
  dropZone.addEventListener('dragleave', () => dropZone.classList.remove('drag-over'));
  dropZone.addEventListener('drop', function (e) {
    e.preventDefault();
    this.classList.remove('drag-over');
    compressAndAdd(e.dataTransfer.files[0]);
  });
  dropZone.addEventListener('click', () => fileInput.click());
  fileInput.addEventListener('change', function () { compressAndAdd(this.files[0]); this.value = ''; });

  // ── Recorte de print ────────────────────────────────────────────────────
  // Seleção em pixels da imagem original. Em prints capturados pelo link, a faixa
  // do topo (link + data/hora) fica fora da área selecionável e é recolocada
  // acima do recorte, para não se perder a comprovação.
  const cropModalEl = document.getElementById('modal-crop');
  const cropScroll  = document.getElementById('crop-scroll');
  const cropStage   = document.getElementById('crop-stage');
  const cropImg     = document.getElementById('crop-img');
  const cropSelEl   = document.getElementById('crop-sel');
  const cropHdrMask = document.getElementById('crop-header-mask');
  const cropHdrHint = document.getElementById('crop-header-hint');
  const cropInfo    = document.getElementById('crop-info');
  const btnCropOk   = document.getElementById('btn-crop-apply');
  const CROP_MIN    = 20;   // px da imagem original
  let crop = null;          // {ss, natW, natH, minY, scale, sel:{x,y,w,h}, drag}

  function cropScale() { return cropImg.getBoundingClientRect().width / crop.natW; }

  function renderCropSel() {
    const s = crop.sel, k = cropScale();
    const ok = s && s.w >= CROP_MIN && s.h >= CROP_MIN;
    cropSelEl.classList.toggle('d-none', !s);
    if (s) {
      Object.assign(cropSelEl.style, {
        left: s.x * k + 'px', top: s.y * k + 'px', width: s.w * k + 'px', height: s.h * k + 'px',
      });
    }
    btnCropOk.disabled = !ok;
    cropInfo.textContent = s ? `${Math.round(s.w)} × ${Math.round(s.h)} px` : '';
  }

  let cropPendente = null;

  function abrirRecorte(id) {
    const s = screenshots.find(x => x.id === id);
    if (!s || !cropModalEl) return;
    // A imagem só é carregada com a janela visível (antes disso ela não tem largura)
    cropPendente = s;
    bootstrap.Modal.getOrCreateInstance(cropModalEl).show();
  }

  function carregarRecorte(s) {
    cropImg.onload = function () {
      const natW = cropImg.naturalWidth, natH = cropImg.naturalHeight;
      const faixa = Math.min(s.faixa || 0, natH - CROP_MIN);
      const largura = Math.min(natW, cropScroll.clientWidth - 16);
      cropImg.style.width = largura + 'px';
      crop = { ss: s, natW, natH, minY: faixa, sel: null, drag: null };
      cropHdrMask.style.height = faixa * (largura / natW) + 'px';
      cropHdrMask.classList.toggle('d-none', !faixa);
      cropHdrHint.classList.toggle('d-none', !faixa);
      renderCropSel();
      cropScroll.scrollTop = 0;
    };
    cropImg.src = s.type === 'existing' ? `/screenshots/${s.path}` : s.dataUrl;
  }

  function cropPoint(e) {
    const r = cropImg.getBoundingClientRect(), k = r.width / crop.natW;
    return {
      x: Math.max(0, Math.min(crop.natW, (e.clientX - r.left) / k)),
      y: Math.max(crop.minY, Math.min(crop.natH, (e.clientY - r.top) / k)),
    };
  }

  if (cropStage) {
    cropStage.addEventListener('pointerdown', function (e) {
      if (!crop || e.button !== 0) return;
      e.preventDefault();
      const p = cropPoint(e);
      const handle = e.target.closest('[data-h]');
      const s = crop.sel;
      if (handle && s) {
        // Canto oposto fica fixo
        const h = handle.dataset.h;
        crop.drag = { mode: 'new', ax: h.includes('w') ? s.x + s.w : s.x,
                                   ay: h.includes('n') ? s.y + s.h : s.y };
      } else if (s && e.target.closest('#crop-sel')) {
        crop.drag = { mode: 'move', dx: p.x - s.x, dy: p.y - s.y };
      } else {
        crop.drag = { mode: 'new', ax: p.x, ay: p.y };
        crop.sel = { x: p.x, y: p.y, w: 0, h: 0 };
      }
      cropStage.setPointerCapture(e.pointerId);
      renderCropSel();
    });

    cropStage.addEventListener('pointermove', function (e) {
      if (!crop || !crop.drag) return;
      // Rolagem automática perto das bordas (prints de página inteira são altos)
      const sr = cropScroll.getBoundingClientRect();
      if (e.clientY > sr.bottom - 40) cropScroll.scrollTop += 20;
      else if (e.clientY < sr.top + 40) cropScroll.scrollTop -= 20;
      const p = cropPoint(e), d = crop.drag;
      if (d.mode === 'move') {
        const s = crop.sel;
        s.x = Math.max(0, Math.min(crop.natW - s.w, p.x - d.dx));
        s.y = Math.max(crop.minY, Math.min(crop.natH - s.h, p.y - d.dy));
      } else {
        crop.sel = { x: Math.min(d.ax, p.x), y: Math.min(d.ay, p.y),
                     w: Math.abs(p.x - d.ax), h: Math.abs(p.y - d.ay) };
      }
      renderCropSel();
    });

    const fimArraste = function () {
      if (!crop || !crop.drag) return;
      crop.drag = null;
      if (crop.sel && (crop.sel.w < CROP_MIN || crop.sel.h < CROP_MIN)) crop.sel = null;
      renderCropSel();
    };
    cropStage.addEventListener('pointerup', fimArraste);
    cropStage.addEventListener('pointercancel', fimArraste);
    window.addEventListener('resize', function () { if (crop) renderCropSel(); });

    btnCropOk.addEventListener('click', function () {
      if (!crop || !crop.sel) return;
      const s = crop.sel;
      const sx = Math.round(s.x), sy = Math.round(s.y);
      const sw = Math.round(s.w), sh = Math.round(s.h);
      const faixa = crop.minY;
      const canvas = document.createElement('canvas');
      const ctx = canvas.getContext('2d');
      if (faixa > 0) {
        // Faixa original (largura total) + recorte centralizado abaixo dela
        canvas.width = crop.natW;
        canvas.height = faixa + sh;
        ctx.fillStyle = '#fff';
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.drawImage(cropImg, 0, 0, crop.natW, faixa, 0, 0, crop.natW, faixa);
        ctx.drawImage(cropImg, sx, sy, sw, sh, Math.round((crop.natW - sw) / 2), faixa, sw, sh);
      } else {
        canvas.width = sw;
        canvas.height = sh;
        ctx.drawImage(cropImg, sx, sy, sw, sh, 0, 0, sw, sh);
      }
      // O print recortado substitui o original na mesma posição
      const ss = crop.ss;
      ss.type = 'new';
      ss.dataUrl = canvas.toDataURL('image/jpeg', 0.9);
      ss.faixa = faixa;
      delete ss.path;
      renderScreenshots();
      bootstrap.Modal.getOrCreateInstance(cropModalEl).hide();
    });

    cropModalEl.addEventListener('shown.bs.modal', function () {
      if (cropPendente) { carregarRecorte(cropPendente); cropPendente = null; }
    });
    cropModalEl.addEventListener('hidden.bs.modal', function () {
      crop = null;
      cropSelEl.classList.add('d-none');
      cropImg.removeAttribute('src');
    });
  }

  // ── Captura de página pelo link ─────────────────────────────────────────
  const printUrlInput  = document.getElementById('print-url-input');
  const btnPrintUrl    = document.getElementById('btn-print-url');
  const printUrlStatus = document.getElementById('print-url-status');
  let capturando = false;

  function setPrintStatus(html, cls) {
    if (!printUrlStatus) return;
    printUrlStatus.className = 'form-text ' + (cls || '');
    printUrlStatus.innerHTML = html;
  }

  async function capturarPagina() {
    const url = printUrlInput.value.trim();
    if (!url || capturando) return;
    capturando = true;
    btnPrintUrl.disabled = true;
    printUrlInput.readOnly = true;
    btnPrintUrl.querySelector('.spinner-border').classList.remove('d-none');
    setPrintStatus('<i class="bi bi-hourglass-split me-1"></i>Abrindo a página e capturando… (pode levar até 1 minuto)', 'text-muted');
    try {
      const resp = await fetch('/api/print-url', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: url }),
      });
      let data = {};
      try { data = await resp.json(); } catch (_) { /* resposta não-JSON */ }
      if (!resp.ok || !data.data_url) {
        throw new Error(data.error || `Erro ${resp.status} na captura.`);
      }
      screenshots.push({ id: ++ssIdx, type: 'new', dataUrl: data.data_url, faixa: data.faixa_px || 0 });
      renderScreenshots();
      printUrlInput.value = '';
      setPrintStatus(`<i class="bi bi-check-circle me-1"></i>Página capturada em ${data.capturado_em} (${data.tamanho_kb} KB). Confira o print antes de salvar.`, 'text-success');
    } catch (err) {
      const msg = document.createElement('span');
      msg.textContent = err.message;
      setPrintStatus('<i class="bi bi-exclamation-triangle me-1"></i>', 'text-danger');
      printUrlStatus.appendChild(msg);
    } finally {
      capturando = false;
      btnPrintUrl.disabled = false;
      printUrlInput.readOnly = false;
      btnPrintUrl.querySelector('.spinner-border').classList.add('d-none');
    }
  }

  if (btnPrintUrl && printUrlInput) {
    btnPrintUrl.addEventListener('click', capturarPagina);
    printUrlInput.addEventListener('keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); capturarPagina(); }
    });
  }

  document.addEventListener('paste', function (e) {
    for (const item of (e.clipboardData ? e.clipboardData.items : [])) {
      if (item.type.startsWith('image/')) { compressAndAdd(item.getAsFile()); break; }
    }
  });

  form.querySelectorAll('input[name="referencia_preco"]').forEach(function (r) {
    r.addEventListener('change', function () {
      const refInvalid = document.getElementById('referencia-invalid');
      if (refInvalid) refInvalid.classList.add('d-none');
    });
  });

  // ── Validação no submit ──────────────────────────────────────────────────
  form.addEventListener('submit', function (e) {
    if (capturando) {
      e.preventDefault();
      setPrintStatus('<i class="bi bi-hourglass-split me-1"></i>Aguarde o fim da captura da página antes de salvar.', 'text-warning');
      return;
    }
    if (currentMetodologia !== 'M3') {
      if (prices.length === 0) {
        e.preventDefault();
        if (priceInput) { priceInput.classList.add('is-invalid'); priceInput.focus(); }
        return;
      }
    } else {
      const ipcaVal = ipcaInput ? parseBRL(ipcaInput.value.trim()) : NaN;
      if (isNaN(ipcaVal) || ipcaVal < 0) {
        e.preventDefault();
        if (ipcaInput) { ipcaInput.classList.add('is-invalid'); ipcaInput.focus(); }
        return;
      }
      if (ipcaInput) ipcaInput.classList.remove('is-invalid');
    }
    const valStr = avgInput ? avgInput.value.trim() : '';
    const valNum = parseBRL(valStr);
    if (!valStr || isNaN(valNum) || valNum <= 0) {
      e.preventDefault();
      if (avgInput) { avgInput.classList.add('is-invalid'); avgInput.focus(); }
      return;
    }
    if (avgInput) avgInput.classList.remove('is-invalid');
    if (currentMetodologia === 'M1' && !form.querySelector('input[name="referencia_preco"]:checked')) {
      e.preventDefault();
      const refInvalid = document.getElementById('referencia-invalid');
      if (refInvalid) refInvalid.classList.remove('d-none');
      if (sectionReferencia) sectionReferencia.scrollIntoView({ behavior: 'smooth', block: 'center' });
      return;
    }
    if (currentMetodologia === 'M2') {
      // M2 não envia prints; envia os bens do acervo usados
      form.querySelectorAll('[name^="screenshot_data_"]').forEach(el => el.remove());
      const acervoJson = document.getElementById('acervo_json');
      if (acervoJson) acervoJson.value = JSON.stringify(priceSrc.filter(Boolean));
    }
    if (currentMetodologia === 'M1' && screenshots.length === 0) {
      if (!confirm('Nenhum print de comprovante foi anexado.\nDeseja salvar assim mesmo?')) {
        e.preventDefault();
      }
    }
  });

  // ── Filtro da sidebar ────────────────────────────────────────────────────
  const sidebarSearch      = document.getElementById('sidebar-search');
  const sidebarOnlyPending = document.getElementById('sidebar-only-pending');

  function filterSidebar() {
    const q       = sidebarSearch ? sidebarSearch.value.trim().toLowerCase() : '';
    const pending = sidebarOnlyPending ? sidebarOnlyPending.checked : false;
    document.querySelectorAll('.sidebar-item').forEach(function (el) {
      const text     = el.textContent.toLowerCase();
      const isDone   = el.classList.contains('sidebar-done');
      const matchQ   = !q || text.includes(q);
      const matchP   = !pending || !isDone;
      el.style.display = (matchQ && matchP) ? '' : 'none';
    });
  }

  if (sidebarSearch)      sidebarSearch.addEventListener('input', filterSidebar);
  if (sidebarOnlyPending) sidebarOnlyPending.addEventListener('change', filterSidebar);

  // ── Inicialização com dados do servidor ─────────────────────────────────
  window.initAvaliar = function (existingPrices, existingPaths, existingValorMercado,
                                  existingMetodologia, existingIpcaPercentual, existingAcervo) {
    prices = (existingPrices || []).map(Number).filter(n => !isNaN(n));
    // Liga cada bem do acervo já usado (M2) ao preço de mesmo valor
    const pendentes = (existingAcervo || []).slice();
    priceSrc = prices.map(function (p) {
      const k = pendentes.findIndex(a => Math.abs(Number(a.valor) - p) < 0.005);
      return k >= 0 ? pendentes.splice(k, 1)[0] : null;
    });
    renderPrices();  // calcula média e preenche avg-input

    // Se o valor salvo difere da média calculada, é uma edição manual anterior (M1/M2)
    if (existingValorMercado !== null && existingValorMercado !== undefined && avgInput) {
      const calculado = calcAvgFromPrices();
      if (calculado === null || Math.abs(existingValorMercado - calculado) > 0.01) {
        avgInput.value = formatBRL(existingValorMercado);
        avgInput.dataset.manual = '1';
        checkAvgDiff();
      }
    }

    (existingPaths || []).forEach(path => {
      const m = /_f(\d+)\.jpg$/.exec(path);   // altura da faixa com data/link, se houver
      screenshots.push({ id: ++ssIdx, type: 'existing', path, faixa: m ? parseInt(m[1]) : 0 });
    });
    renderScreenshots();

    // Restaurar metodologia
    const met = existingMetodologia || 'M1';
    const radio = document.querySelector(`input[name="metodologia"][value="${met}"]`);
    if (radio) radio.checked = true;
    switchMetodologia(met);

    // Restaurar IPCA
    if (met === 'M3' && existingIpcaPercentual !== null && existingIpcaPercentual !== undefined) {
      if (ipcaInput) {
        ipcaInput.value = formatBRL(existingIpcaPercentual);
        updateIPCAValor();
      }
    }
  };
})();
