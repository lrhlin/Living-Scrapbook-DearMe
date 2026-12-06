'use strict';

(() => {
  const book={catalog:[],selected:new Map(),current:null,page:0,busy:false,loading:null,theme:'minimal',handwriting:'fonts',handwritingReady:false,sourceEntryId:null,draftProvider:localStorage.getItem('dearme-draft-provider')||'auto'};
  const today=()=>{const d=new Date();return d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0');};
  const formatDate=value=>new Date(value+'T12:00:00').toLocaleDateString(undefined,{year:'numeric',month:'long',day:'numeric'});
  const smooth=()=>matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth';

  async function bookApi(path,options) {
    const response=await fetch('/api/v1/scrapbook'+path,options);
    let value;
    try {value=await response.json();} catch {throw new Error('Start the local server, then try again.');}
    if (!response.ok) {
      const detail=Array.isArray(value.detail)?value.detail.map(item=>item.msg).join(' '):value.detail;
      throw new Error(detail||'Please try adding your entry again.');
    }
    return value;
  }
  function error(message) {$('#entry-error').textContent=message;$('#entry-error').hidden=false;}
  function updateControls() {
    const amount=book.selected.size;
    for (const button of document.querySelectorAll('.template-option')) button.disabled=book.busy;
    for (const button of document.querySelectorAll('#handmade-copy-button,#edit-entry-words,#new-entry-button,#delete-entry-button,.delete-saved-entry')) button.disabled=book.busy;
    for (const button of document.querySelectorAll('.handwriting-retry')) button.disabled=book.busy||!book.handwritingReady;
    $('#selected-sticker-count').textContent=amount+' selected';
    $('#clear-sticker-selection').disabled=book.busy||!amount;
    $('#entry-character-count').textContent=$('#entry-text').value.length.toLocaleString()+' / 20,000';
    $('#entry-add').disabled=book.busy||(!amount&&!$('#entry-text').value.trim());
    $('#draft-entry-text').disabled=book.busy||!$('#entry-phrase').value.trim();
  }
  function setBusy(busy,operation='save') {
    book.busy=busy;
    for (const field of document.querySelectorAll('#entry-form input,#entry-form textarea,#entry-form select,#sticker-picker-grid input')) field.disabled=busy;
    $('#entry-add span').textContent=busy&&operation==='save'?'Arranging pages…':'Add';
    $('#draft-entry-text').disabled=busy;
    $('#entry-saving').hidden=!busy;
    $('#entry-saving h3').textContent=busy&&operation==='draft'?'Writing your draft.':'Putting your pages together.';
    $('#entry-saving p').textContent=busy&&operation==='draft'?providerNames[selectedDraftProvider()]+' is shaping your phrase with the selected writing style.':book.handwriting!=='fonts'&&book.handwritingReady?'OpenAI is creating and checking the handwriting passages. Your original words will stay selectable.':'Arranging the text, placing your stickers, and saving the entry locally.';
    updateControls();
  }
  function updateWritingMode() {
    const phraseMode=$('#entry-mode').value==='phrase';
    $('#ai-writing-panel').hidden=!phraseMode;
    $('#writing-samples-panel').hidden=$('#entry-writing-style').value!=='personal';
    updateControls();
  }
  function selectedDraftProvider() {
    return book.draftProvider==='auto'?state.provider:book.draftProvider;
  }
  function updateDraftProvider() {
    const provider=selectedDraftProvider(),info=state.status?.providers[provider];
    $('#entry-draft-provider').value=book.draftProvider;
    $('#entry-draft-provider option[value="auto"]').textContent='Same as sticker maker · '+providerNames[state.provider];
    $('#draft-provider-help').textContent=providerNames[provider]+(info?' · '+(info.text_model||info.model)+' · '+info.key_file:'');
  }
  function renderPicker() {
    const term=$('#sticker-search').value.trim().toLowerCase();
    const source=$('#sticker-source').value;
    const visible=book.catalog.filter(item=>item.label.toLowerCase().includes(term)
      &&(source==='all'||(source==='yours')===item.id.startsWith('job:')));
    const cards=visible.map(item=>{
      const checkbox=el('input',{type:'checkbox','aria-label':'Select '+item.label});
      checkbox.checked=book.selected.has(item.id);checkbox.disabled=book.busy;
      checkbox.addEventListener('change',()=>{
        if (checkbox.checked) {
          if (book.selected.size>=50) {checkbox.checked=false;toast('You can use up to 50 stickers in one entry.');return;}
          book.selected.set(item.id,item);
        } else book.selected.delete(item.id);
        checkbox.closest('label').classList.toggle('selected',checkbox.checked);updateControls();
      });
      return el('label',{class:'sticker-choice'+(checkbox.checked?' selected':'')},[
        checkbox,el('img',{src:item.image_url,alt:'',loading:'lazy'}),
        el('strong',{text:item.label}),el('span',{class:'sticker-choice-source',text:item.source})
      ]);
    });
    $('#sticker-picker-grid').replaceChildren(...cards);$('#picker-empty').hidden=cards.length>0;
    updateControls();
  }
  async function loadStickers() {
    book.catalog=await bookApi('/stickers');
    for(const item of book.catalog)if(book.selected.has(item.id))book.selected.set(item.id,item);
    renderPicker();
  }
  async function loadHandwriting() {
    const status=await bookApi('/handwriting');
    book.handwritingReady=status.ready;
    const preferred=localStorage.getItem('dearme-handwriting-mode');
    book.handwriting=status.ready?(preferred||status.default_mode):'fonts';
    $('#entry-handwriting').value=book.handwriting;
    $('#entry-handwriting option[value="auto"]').disabled=!status.ready;
    updateHandwritingHelp();
    if(book.current)handwritingDetails(book.current);
    updateControls();
  }
  function updateHandwritingHelp() {
    $('#handwriting-help').textContent=book.handwriting!=='fonts'&&book.handwritingReady?'OpenAI creates and checks an image for the title and each passage. Your original words stay searchable.':'Caveat and LXGW WenKai lettering, rendered locally.'+(!book.handwritingReady?' Add oaikey.txt to enable OpenAI image handwriting.':'');
  }
  function textLayer(lines) {
    const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg');
    svg.setAttribute('viewBox','0 0 900 1200');svg.setAttribute('aria-label','Selectable scrapbook text');
    for (const line of lines) {
      const text=document.createElementNS(ns,'text');
      for (const [name,value] of Object.entries({x:line.x,y:line.y+line.font_size*.85,'font-size':line.font_size,
        textLength:line.width,lengthAdjust:'spacingAndGlyphs','font-family':'sans-serif',transform:'rotate('+line.rotation+' '+line.x+' '+line.y+')'})) text.setAttribute(name,value);
      text.textContent=line.text;svg.append(text);
    }
    $('#entry-text-layer').replaceChildren(svg);
  }
  function handwritingDetails(entry) {
    const writing=entry.handwriting||{mode:'fonts',passages:[]};
    const count=writing.image_count||0;
    $('#entry-handwriting-status').textContent=writing.mode==='image'?'OpenAI handwriting · original text is selectable':writing.mode==='mixed'?count+' image passages · remaining lettering uses fonts':'Font handwriting · original text is selectable';
    $('#handwriting-details').hidden=!writing.passages.length;
    $('#handwriting-passages').replaceChildren(...writing.passages.map((passage,index)=>{
      const button=el('button',{type:'button',class:'secondary-button handwriting-retry',text:passage.mode==='image'?'Rewrite this passage':'Try image handwriting'});
      button.disabled=!book.handwritingReady;
      button.addEventListener('click',async()=>{
        if(book.busy)return;setBusy(true,'handwriting');
        try {
          const copy=await bookApi('/entries/'+entry.id+'/handwriting/'+passage.id,{method:'POST'});
          openEntry(copy);await loadEntries();toast('Updated handwriting, saved as a new entry.');
        } catch(e){error(e.message);} finally{setBusy(false);}
      });
      return el('div',{class:'handwriting-passage'},[el('strong',{text:(passage.kind==='title'?'Title':'Passage '+index)+' · '+(passage.mode==='image'?'Transcription checked':'Font lettering')}),el('p',{text:passage.source}),button]);
    }));
  }
  async function loadEntries() {
    const entries=await bookApi('/entries');
    $('#scrapbook-count').textContent=entries.length;
    $('#saved-entry-total').textContent=entries.length?entries.length+' saved '+(entries.length===1?'entry':'entries'):'';
    $('#saved-entries-empty').hidden=entries.length>0;
    $('#saved-entries-grid').replaceChildren(...entries.map(entry=>{
      const button=el('button',{type:'button',class:'saved-entry-card','aria-label':'Open '+entry.title},[
        el('div',{class:'saved-entry-thumb'},[el('img',{src:entry.image_url,alt:'',loading:'lazy'})]),
        el('div',{class:'saved-entry-card-info'},[
          el('span',{class:'saved-entry-date',text:formatDate(entry.date)}),el('h3',{text:entry.title}),
          el('p',{text:(entry.theme_label||'Minimal')+' · '+entry.page_count+' '+(entry.page_count===1?'page':'pages')+' · '+entry.sticker_count+' '+(entry.sticker_count===1?'sticker':'stickers')})
        ])
      ]);
      button.addEventListener('click',async()=>{try {openEntry(await bookApi('/entries/'+entry.id));} catch(e){error(e.message);}});
      const remove=el('button',{type:'button',class:'delete-button delete-saved-entry',text:'Delete','aria-label':'Delete entry '+entry.title});
      remove.disabled=book.busy;remove.addEventListener('click',()=>deleteEntry(entry,remove));
      return el('div',{class:'saved-entry-item'},[button,remove]);
    }));
  }
  async function deleteEntry(entry,button) {
    if(book.busy)return;
    button.disabled=true;
    try {
      await bookApi('/entries/'+entry.id,{method:'DELETE'});
      if(book.current?.id===entry.id) {
        book.current=null;$('#entry-viewer').hidden=true;
        history.replaceState(null,'',location.pathname+'#scrapbook');
      }
      if(book.sourceEntryId===entry.id)book.sourceEntryId=null;
      await loadEntries();
      toast('Scrapbook entry deleted.',async()=>{
        const restored=await bookApi('/entries/'+entry.id+'/restore',{method:'POST'});
        await loadEntries();openEntry(restored);toast('Scrapbook entry restored.');
      });
    } catch(e){button.disabled=false;error(e.message);toast(e.message);}
  }
  function showPage() {
    if (!book.current) return;
    const page=book.current.pages[book.page];
    textLayer(page.text_layer||[]);
    $('#entry-page-number').textContent='Page '+(book.page+1)+' of '+book.current.page_count;
    $('#previous-entry-page').disabled=book.page===0;
    $('#next-entry-page').disabled=book.page===book.current.page_count-1;
    $('#scrapbook-page-loading').hidden=false;
    const preview=$('#scrapbook-page-preview');
    preview.onload=()=>{$('#scrapbook-page-loading').hidden=true;};
    preview.onerror=()=>{$('#scrapbook-page-loading').textContent='Use the download link to open this page.';};
    preview.src=page.image_url;preview.alt=book.current.title+', page '+(book.page+1)+' of '+book.current.page_count;
    $('#entry-page-svg').href=page.svg_url+'?download=true';
    $('#entry-page-png').href=page.image_url+'?download=true';
  }
  function openEntry(entry,scroll=true) {
    book.current=entry;book.page=0;
    $('#saved-entry-title').textContent=entry.title;
    $('#entry-transcript-text').textContent=entry.text||'This entry tells its story with stickers.';
    $('#saved-entry-summary').textContent=formatDate(entry.date)+' · '+(entry.theme_label||'Minimal')+' style · '+entry.page_count+' '+(entry.page_count===1?'page':'pages')+' · '+entry.sticker_count+' '+(entry.sticker_count===1?'sticker':'stickers');
    $('#entry-download-all').href=entry.download_url;
    $('#entry-download-pdf').hidden=!entry.pdf_url;
    if(entry.pdf_url)$('#entry-download-pdf').href=entry.pdf_url;
    handwritingDetails(entry);
    $('#entry-viewer').hidden=false;showPage();
    updateControls();
    history.replaceState(null,'','?entry='+entry.id+'#scrapbook');
    if (scroll) $('#entry-viewer').scrollIntoView({behavior:smooth(),block:'start'});
  }
  function clearDraft() {
    $('#entry-form').reset();$('#entry-date').value=today();$('#entry-handwriting').value=book.handwriting;book.sourceEntryId=null;book.selected.clear();updateWritingMode();renderPicker();
    updateDraftProvider();
  }
  async function draftStory() {
    if (book.busy) return;
    const phrase=$('#entry-phrase').value.trim(),style=$('#entry-writing-style').value,provider=selectedDraftProvider();
    const files=style==='personal'?Array.from($('#entry-style-samples').files):[];
    if (!phrase) {error('Add a phrase or a few memory notes first.');return;}
    if (style==='personal'&&(files.length<1||files.length>5)) {error('Choose 1–5 .txt or .md samples to learn your writing style.');return;}
    if (files.some(file=>file.size>128*1024)) {error('Each writing sample must be smaller than 128 KB.');return;}
    $('#entry-error').hidden=true;setBusy(true,'draft');
    try {
      const samples=await Promise.all(files.map(file=>file.text()));
      if (samples.some(sample=>sample.length>12_000)||samples.reduce((total,sample)=>total+sample.length,0)>30_000) {
        throw new Error('Keep each sample under 12,000 characters and all samples under 30,000 characters.');
      }
      const draft=await bookApi('/draft',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
        phrase,style,samples,provider,title:$('#entry-title').value,date:$('#entry-date').value,
        sticker_labels:[...book.selected.values()].map(item=>item.label)
      })});
      $('#entry-text').value=draft.text;
      if (!$('#entry-title').value.trim()&&draft.title) $('#entry-title').value=draft.title;
      updateControls();toast('Draft ready. Edit it before adding it to your scrapbook.');
    } catch(e) {error(e.message);}
    finally {setBusy(false);}
  }
  async function addEntry(event) {
    event.preventDefault();if(book.busy||$('#entry-add').disabled)return;
    $('#entry-error').hidden=true;setBusy(true);
    try {
      const entry=await bookApi('/entries',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
        title:$('#entry-title').value,text:$('#entry-text').value,date:$('#entry-date').value,sticker_ids:[...book.selected.keys()],theme:book.theme,handwriting:book.handwriting,source_entry_id:book.sourceEntryId
      })});
      openEntry(entry);clearDraft();await loadEntries();
      toast('Added to your scrapbook · '+entry.page_count+' '+(entry.page_count===1?'page':'pages'));
    } catch(e) {error(e.message);}
    finally {setBusy(false);}
  }
  async function refresh() {
    if (book.loading) return book.loading;
    book.loading=Promise.all([loadStickers(),loadEntries()]).catch(e=>error(e.message)).finally(()=>{book.loading=null;});
    return book.loading;
  }

  $('#entry-date').value=today();
  $('#entry-form').addEventListener('submit',addEntry);
  for (const button of document.querySelectorAll('.template-option')) button.addEventListener('click',()=>{
    if(book.busy)return;
    book.theme=button.dataset.template;
    for (const option of document.querySelectorAll('.template-option')) {
      const selected=option===button;option.classList.toggle('active',selected);option.setAttribute('aria-pressed',String(selected));
    }
  });
  $('#entry-text').addEventListener('input',updateControls);
  $('#entry-handwriting').addEventListener('change',event=>{book.handwriting=event.target.value;localStorage.setItem('dearme-handwriting-mode',book.handwriting);updateHandwritingHelp();});
  $('#entry-phrase').addEventListener('input',updateControls);
  $('#entry-mode').addEventListener('change',updateWritingMode);
  $('#entry-writing-style').addEventListener('change',updateWritingMode);
  $('#entry-draft-provider').addEventListener('change',event=>{
    book.draftProvider=event.target.value;localStorage.setItem('dearme-draft-provider',book.draftProvider);updateDraftProvider();
  });
  window.addEventListener('studio:provider-changed',updateDraftProvider);
  $('#draft-entry-text').addEventListener('click',draftStory);
  $('#sticker-search').addEventListener('input',renderPicker);
  $('#sticker-source').addEventListener('change',renderPicker);
  $('#clear-sticker-selection').addEventListener('click',()=>{book.selected.clear();renderPicker();});
  $('#previous-entry-page').addEventListener('click',()=>{if(book.page>0){book.page--;showPage();}});
  $('#next-entry-page').addEventListener('click',()=>{if(book.current&&book.page<book.current.page_count-1){book.page++;showPage();}});
  $('#new-entry-button').addEventListener('click',()=>{clearDraft();history.replaceState(null,'',location.pathname+'#scrapbook');$('#entry-form').scrollIntoView({behavior:smooth(),block:'start'});$('#entry-title').focus({preventScroll:true});});
  $('#delete-entry-button').addEventListener('click',()=>{if(book.current)deleteEntry(book.current,$('#delete-entry-button'));});
  $('#edit-entry-words').addEventListener('click',()=>{
    if(book.busy||!book.current)return;
    const entry=book.current;
    $('#entry-title').value=entry.title;$('#entry-text').value=entry.text;$('#entry-date').value=entry.date;
    book.sourceEntryId=entry.id;book.theme=entry.theme||'minimal';
    book.selected=new Map(entry.stickers.map(item=>[item.id,item]));
    for(const button of document.querySelectorAll('.template-option')){const active=button.dataset.template===book.theme;button.classList.toggle('active',active);button.setAttribute('aria-pressed',String(active));}
    renderPicker();$('#entry-form').scrollIntoView({behavior:smooth(),block:'start'});$('#entry-text').focus({preventScroll:true});
    toast('Edit your words, then Add to save a new version.');
  });
  $('#handmade-copy-button').addEventListener('click',async()=>{
    if(book.busy||!book.current)return;
    const button=$('#handmade-copy-button');
    setBusy(true,'handwriting');button.textContent='Putting it together…';
    try {
      const entry=await bookApi('/entries/'+book.current.id+'/handmade',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({handwriting:book.handwriting})});
      openEntry(entry);await loadEntries();toast('A handmade copy, ready to keep.');
    } catch(e){error(e.message);}
    finally {setBusy(false);button.textContent='Make a handmade copy';}
  });
  window.addEventListener('scrapbook:open',refresh);
  window.addEventListener('scrapbook:stickers-updated',()=>{loadStickers().catch(e=>error(e.message));});
  window.addEventListener('scrapbook:sticker-deleted',event=>{book.selected.delete(event.detail);renderPicker();});
  window.addEventListener('scrapbook:pick',async event=>{
    if(book.busy){toast('Wait for your current entry to finish.');return;}
    try {
      await loadStickers();const item=book.catalog.find(candidate=>candidate.id===event.detail);
      if (!item) throw new Error('Refresh the page to choose this sticker.');
      if (book.selected.size>=50&&!book.selected.has(item.id)) throw new Error('You can use up to 50 stickers in one entry.');
      book.selected.set(item.id,item);renderPicker();location.hash='scrapbook';
      $('#entry-form').scrollIntoView({behavior:smooth(),block:'start'});toast(item.label+' selected for your entry.');
    } catch(e){error(e.message);}
  });
  refresh();
  loadHandwriting().catch(e=>error(e.message));
  updateWritingMode();
  updateDraftProvider();
  const requested=new URLSearchParams(location.search).get('entry');
  if (/^[a-f0-9]{32}$/.test(requested||'')) bookApi('/entries/'+requested).then(entry=>openEntry(entry,false)).catch(e=>error(e.message));
})();
