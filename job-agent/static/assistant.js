"use strict";

(() => {
  let knowledge;
  let rules;
  let attempt;
  let generation = 0;
  let pending;
  let preparedAttempt;
  let jobReview;
  const form = byId("reuse-settings");
  function initializeRules(values) {
    rules = values;
    for (const [key, value] of Object.entries(values)) form.elements[key].checked = value;
    for (const control of form.elements) control.disabled = false;
  }
  form.onsubmit = async event => {
    event.preventDefault();
    await report("reuse-status", async () => {
      const values = Object.fromEntries(Object.keys(rules).map(key => [key, form.elements[key].checked]));
      initializeRules(await request("/api/ai/reuse-settings","PUT",values));
      generation++;
      byId("screen-suggest").removeAttribute("aria-busy");
      prepareAuthorized();
      feedback("reuse-status","Answer reuse settings saved.");
    })();
  };
  document.addEventListener("screening-context", ({detail}) => {
    const active = detail && !["Stopped","Failed","Submitted","Skipped","Finished without submission"].includes(detail.status) ? detail : null;
    const id = active?.attempt_id || null;
    if (attempt !== undefined && attempt !== id) {
      generation++;
      byId("screen-suggest").removeAttribute("aria-busy");
      byId("screen-queue").replaceChildren();
      byId("authorized-questions").replaceChildren();
      preparedAttempt = null;
    }
    attempt = id;
    jobReview = active;
    prepareAuthorized();
    byId("screen-job").hidden = !active?.screening_open;
    byId("screen-job").textContent = active?.screening_open ? "Chromium is waiting for review. Paste the screening question below." : "";
  });
  let memories = [];
  const category = byId("fact-category");
  const value = byId("fact-value");
  const consent = byId("cloud-consent");
  function node(tag, text) {
    const element = document.createElement(tag);
    element.textContent = text;
    return element;
  }
  function button(label, fn) {
    const b = node("button",label);
    b.type = "button";
    b.className = "button secondary small";
    b.addEventListener("click", async () => {
      b.disabled = true;
      try { await fn(); } finally { b.disabled = false; }
    });
    return b;
  }
  function report(id, action) {
    return async () => {
      try { await action(); } catch (error) { feedback(id,error.message,"error"); }
    };
  }
  async function updateKnowledge(facts, allowed) {
    knowledge = await request("/api/knowledge-base","PUT",{facts,consent:allowed,revision:knowledge.revision});
  }
  function factState() {
    const saved = knowledge.facts[category.value] || "";
    const indicator = byId("fact-indicator");
    indicator.textContent = value.value !== saved ? "Unsaved changes" : saved ? "Confirmed fact" : "";
    indicator.classList.toggle("verified",Boolean(saved && value.value === saved));
    byId("fact-count").textContent = Object.keys(knowledge.facts).length;
  }
  category.onchange = () => { value.value = knowledge.facts[category.value] || ""; factState(); };
  value.addEventListener("input",factState);
  byId("fact-save").onclick = report("fact-status", async () => {
    await updateKnowledge({...knowledge.facts,[category.value]: value.value}, knowledge.consent);
    factState();
    feedback("fact-status","Applicant facts saved.");
  });
  consent.onchange = report("provider-state", async () => {
    try { await updateKnowledge(knowledge.facts,consent.checked); }
    finally { consent.checked = knowledge.consent; }
    renderProvider(await request("/api/ai/status"));
    feedback("provider-state",consent.checked ? "Cloud processing enabled for your account." : "Local processing only.");
  });
  function renderProvider(settings) {
    byId("provider-overview").textContent = settings.provider;
    byId("provider-config").textContent = settings.enabled ? "AI enabled" : "AI disabled";
    const details = byId("provider-details");
    details.replaceChildren();
    for (const [key, val] of [["Provider",settings.provider],["Model",settings.model],["Retrieval",settings.retrieval],
                              ["Cloud processing",settings.consent ? "Allowed" : "Off"]]) {
      const row = node("div","");
      const item = node("dd",val);
      if (key === "Model") item.className = "config-value";
      row.append(node("dt",key),item);
      details.append(row);
    }
    byId("provider-state").classList.remove("verified");
  }
  byId("provider-test").onclick = report("provider-state", async () => {
    const test = byId("provider-test");
    test.disabled = true;
    test.setAttribute("aria-busy","true");
    byId("provider-state").classList.remove("verified");
    feedback("provider-state","Checking provider…","pending");
    try {
      renderProvider(await request("/api/ai/status"));
      const response = await request("/api/ai/test-connection","POST",{});
      feedback("provider-state",response.message);
      byId("provider-state").classList.add("verified");
      notifyDashboard(response.message);
    } finally { test.disabled = false; test.removeAttribute("aria-busy"); }
  });
  function badge(text,tone) {
    const el = node("span",text);
    el.className = "badge";
    if (tone) el.dataset.tone = tone;
    return el;
  }
  function preview(text,length=96) {
    const flat = text.replace(/\s+/g," ").trim();
    return flat.length > length ? flat.slice(0,length-1) + "…" : flat;
  }
  document.addEventListener("resume-suggestions", ({detail}) => {
    const box = byId("fact-suggestions");
    box.replaceChildren();
    byId("excerpt-count").textContent = String(detail.length);
    for (const group of new Set(detail.map(fact => fact.category))) {
      box.append(node("h3",group));
      for (const fact of detail.filter(item => item.category === group)) {
        const item = node("details","");
        item.className = "fact-item";
        const summary = node("summary","");
        const snippet = node("p",preview(fact.text));
        snippet.className = "preview";
        summary.append(badge("Pending review","pending"),snippet);
        const full = node("p",fact.text);
        full.className = "excerpt";
        item.append(summary,full,button("Review fact", () => {
          category.value = fact.category;
          value.value = [knowledge.facts[category.value], fact.text].filter(Boolean).join("\n");
          factState();
          value.focus();
        }));
        box.append(item);
      }
    }
  });
  async function refreshMemory() {
    memories = (await request("/api/answer-memory")).answers;
    byId("memory-count").textContent = memories.length;
    const categories = byId("memory-category");
    const selected = categories.value;
    categories.replaceChildren(new Option("All categories",""));
    for (const name of [...new Set(memories.map(m => m.category))].sort()) categories.add(new Option(name,name));
    categories.value = [...categories.options].some(option => option.value === selected) ? selected : "";
    renderMemory();
  }
  function renderMemory() {
    const list = byId("memory-list");
    list.replaceChildren();
    const query = byId("memory-search").value.trim().toLowerCase();
    const scopes = {general:"General",company:"Company-specific",job:"Job-specific",legacy_job:"Job-specific",legacy:"Legacy scope"};
    for (const m of memories) {
      if (![m.question,m.answer,m.category,m.context].join(" ").toLowerCase().includes(query)) continue;
      const wanted = byId("memory-scope").value;
      if (wanted && scopes[wanted] !== scopes[m.scope]) continue;
      if (byId("memory-category").value && byId("memory-category").value !== m.category) continue;
      const card = node("details","");
      card.className = "memory-item";
      const summary = node("summary","");
      const snippet = node("p",preview(m.answer));
      snippet.className = "preview";
      const meta = node("div","");
      meta.className = "memory-meta";
      const date = new Date(Number(m.updated)/1e6).toLocaleDateString();
      meta.append(badge(m.category),node("span",scopes[m.scope] || m.scope),node("span","Saved " + date));
      summary.append(node("strong",m.question),snippet,meta);
      const label = node("label","Edit approved answer");
      const edit = document.createElement("textarea");
      edit.value = m.answer;
      label.append(edit);
      const change = async (method, makeGeneral=false) => {
        await request("/api/answer-memory/"+m.id,method,{answer:edit.value,updated:m.updated,make_general:makeGeneral});
        await refreshMemory();
        feedback("memory-status",method === "DELETE" ? "Answer deleted." : "Saved answer updated.");
      };
      const actions = node("div","");
      actions.className = "action-row";
      const remove = button("Delete",report("memory-status",()=>{ if (window.confirm("Delete this saved answer?")) return change("DELETE"); }));
      remove.className = "button danger small";
      actions.append(button("Save correction",report("memory-status",()=>change("PUT"))));
      if (m.scope !== "general") actions.append(button("Save as general applicant information",report("memory-status",()=>change("PUT",true))));
      actions.append(remove);
      card.append(summary,label,actions);
      list.append(card);
    }
    if (!list.children.length) {
      const empty = node("div","");
      empty.className = "empty-state";
      empty.append(node("strong",memories.length ? "No matching answers" : "No saved answers yet"),
        node("p",memories.length ? "Try another search or filter." : "Approve a screening answer with Save to memory to see it here."));
      list.append(empty);
    }
  }
  byId("memory-search").oninput = renderMemory;
  byId("memory-scope").onchange = byId("memory-category").onchange = renderMemory;
  function reviewCard(result, onApproved, retry) {
      const card = node("article","");
      card.className = "result-card stack";
      const answer = document.createElement("textarea");
      answer.value = result.suggested_answer || "";
      answer.readOnly = Boolean(result.suggested_answer);
      const editAnswer = button("Edit answer", () => {
        answer.readOnly = false;
        answer.focus();
      });
      const answerLabel = node("label", result.suggested_answer ? "Suggested answer" : "Your answer");
      answerLabel.append(answer);
      const save = document.createElement("input");
      save.type = "checkbox";
      save.checked = rules.save_default;
      const scope = document.createElement("select");
      for (const [key, text] of [["general","General applicant information"],["company","This company"],["job","This job"]]) {
        if (key === "general" || (key === "company" ? result.company : result.job_context)) scope.add(new Option(text,key));
      }
      scope.value = result.default_scope;
      scope.setAttribute("aria-label","Answer memory scope");
      const fact = document.createElement("input");
      fact.type = "checkbox";
      const factLabel = node("label","");
      factLabel.className = "letter-review";
      if (result.fact_category) factLabel.append(fact,node("span","Confirm and update my verified fact: " + result.fact_category));
      const label = node("label","");
      label.className = "letter-review";
      label.append(save, node("span","Save to memory"));
      const message = node("p","");
      message.setAttribute("role","status");
      let copy;
      const approve = button("Approve answer", async () => {
        try {
          const reply = await request("/api/ai/screening/approve","POST",{review_token:result.review_token,answer:answer.value,approved:true,save:save.checked,scope:scope.value,confirm_fact:fact.checked});
          message.textContent = reply.message + ".";
          notifyDashboard(message.textContent);
          editAnswer.remove();
          if (answer.value !== result.suggested_answer) answerSource.textContent = "Manual user input";
          if (fact.checked) {
            knowledge = await request("/api/knowledge-base");
            category.onchange();
          }
          if (onApproved) onApproved(answer.value);
          answer.readOnly = true;
          if (copy) copy.disabled = false;
          approve.remove();
          label.remove();
          scope.remove();
          factLabel.remove();
          if (save.checked) await refreshMemory();
        } catch (error) { message.textContent = error.message; notifyDashboard(error.message,"error"); }
      });
      const answerSource = badge(result.source);
      const actions = node("div","");
      actions.className = "action-row";
      actions.append(approve);
      if (answer.readOnly) actions.append(editAnswer);
      const approvalLabel = () => {
        scope.hidden = !save.checked;
        approve.textContent = save.checked && !onApproved ? "Save answer" : "Approve answer";
      };
      save.addEventListener("change",approvalLabel);
      approvalLabel();
      const evidence = node("details","");
      evidence.className = "evidence";
      evidence.append(node("summary","Answer details"),node("p",result.reason));
      const fieldType = result.answer_type.replaceAll("_"," ");
      evidence.append(node("p",[result.category,fieldType,...result.options].join(" · ")),
        ...result.evidence.map(e => node("p",e)));
      card.append(node("h3",result.question),answerSource,answerLabel,evidence,label,scope,factLabel,actions,message);
      if (retry) card.append(button("Refresh question",report("screen-status",async () => {
        const updated = await retry();
        if (!updated.skipped) card.replaceWith(reviewCard(updated,onApproved,retry));
      })));
      if (!onApproved) {
        copy = button("Copy answer", report("screen-status", async () => {
        if (!answer.value.trim()) throw Error("Enter an answer before copying.");
        await navigator.clipboard.writeText(answer.value);
        feedback("screen-status","Answer copied.");
        }));
        copy.disabled = !result.auto_fill;
        answer.addEventListener("input", () => { copy.disabled = true; });
        actions.append(copy);
      }
      return card;
  }

  async function prepareAuthorized() {
    const job = jobReview;
    if (!rules?.automatic || !job?.screening_open || !job.screening_questions?.length || preparedAttempt === job.attempt_id) return;
    preparedAttempt = job.attempt_id;
    const list = byId("authorized-questions");
    list.replaceChildren();
    for (const question of job.screening_questions) {
      try {
        const retry = () => request("/api/ai/screening/suggest","POST",{...question,automatic:true,attempt_id:job.attempt_id});
        const result = await retry();
        if (attempt !== job.attempt_id || result.skipped) return;
        list.append(reviewCard(result,null,retry));
      } catch (error) {
        if (attempt === job.attempt_id) list.append(node("p",error.message));
        return;
      }
    }
  }

  const screeningFields = ["screen-question","screen-options","screen-type","screen-context","screen-job-id"];
  async function prepare(automatic) {
    const question = byId("screen-question").value.trim();
    if (!question || !rules || (automatic && !rules.automatic)) return;
    const version = ++generation;
    byId("screen-suggest").setAttribute("aria-busy","true");
    feedback("screen-status","Retrieving an answer…");
    try {
      const result = await request("/api/ai/screening/suggest","POST",{question, automatic,
        options:byId("screen-options").value.split("\n").map(s=>s.trim()).filter(Boolean),
        answer_type:byId("screen-type").value, context:byId("screen-context").value, job_id:byId("screen-job-id").value});
      if (version !== generation || result.skipped) return;
      byId("screen-queue").replaceChildren(reviewCard(result));
      feedback("screen-status", result.auto_fill ? "Answer ready to copy" : result.suggested_answer === null ? "Clarification required" : "Review the suggestion");
    } catch (error) {
      if (version === generation) feedback("screen-status",error.message,"error");
    } finally { if (version === generation) byId("screen-suggest").removeAttribute("aria-busy"); }
  }
  for (const id of screeningFields) {
    byId(id).addEventListener("input", () => {
      generation++;
      byId("screen-suggest").removeAttribute("aria-busy");
      clearTimeout(pending);
      byId("screen-queue").replaceChildren();
    });
    byId(id).addEventListener("change", () => {
      clearTimeout(pending);
      pending = setTimeout(() => prepare(true), 200);
    });
  }
  byId("screen-question").addEventListener("paste", () => {
    setTimeout(() => { clearTimeout(pending); pending = setTimeout(() => prepare(true), 350); }, 0);
  });
  byId("screen-suggest").onclick = () => { clearTimeout(pending); prepare(false); };

  const demo = byId("demo-form");
  const steps = [...demo.querySelectorAll("fieldset")];
  const review = byId("demo-review");
  let step;
  let answers;
  async function showStep() {
    const index = step;
    byId("demo-step").hidden = false;
    byId("demo-step").textContent = "Step " + (index+1) + " of " + steps.length + " · " + steps[index].querySelector("legend").textContent;
    steps.forEach((box,i) => { box.hidden = box.disabled = i !== index; });
    const field = steps[index].querySelector("input,select");
    const question = field.labels[0].firstChild.textContent.trim();
    const options = field.options ? [...field.options].map(o => o.value).filter(Boolean) : [];
    const queue = byId("demo-question");
    queue.replaceChildren();
    const next = demo.querySelector("button[type=submit]");
    next.disabled = true;
    const status = byId("demo-status");
    status.textContent = "Checking saved answers…";
    try {
      const result = await request("/api/ai/screening/suggest","POST",{question, options, automatic:true, local_demo:true,
        answer_type:options.length ? "single_choice" : "short_text"});
      if (step !== index) return;
      const transfer = (value,source) => {
        if (step !== index || field.value) return;
        field.value = value;
        if (field.value !== value || !field.checkValidity()) { field.value = ""; return; }
        field.dataset.source = source;
        status.textContent = source;
      };
      if (result.skipped) status.textContent = "Automatic retrieval is off. Enter your answer.";
      else if (result.auto_fill) {
        transfer(result.suggested_answer,result.source);
        if (field.dataset.source === result.source) {
          next.disabled = false;
          demo.requestSubmit();
        }
      }
      else {
        status.textContent = result.suggested_answer === null ? "Clarification required" : "Review the suggested answer";
        queue.append(reviewCard(result,value => transfer(value,"Applicant approved")));
      }
    } catch (error) { status.textContent = error.message + " Enter your answer to continue."; }
    finally { if (step === index) next.disabled = false; }
    field.oninput = () => { field.dataset.source = "Manual user input"; };
  }
  byId("demo-start").onclick = () => {
    if (!rules) return;
    step = 0;
    answers = [];
    demo.reset();
    for (const field of demo.querySelectorAll("fieldset input,fieldset select")) delete field.dataset.source;
    review.hidden = byId("demo-start").hidden = true;
    demo.hidden = false;
    showStep();
  };
  demo.onsubmit = event => {
    event.preventDefault();
    const field = steps[step].querySelector("input,select");
    if (!field.value.trim() || !field.checkValidity()) return;
    answers.push(node("p",field.labels[0].firstChild.textContent + " " + field.value + " · " + (field.dataset.source || "Manual user input")));
    if (++step < steps.length) { showStep(); return; }
    byId("demo-step").textContent = "Final review";
    demo.hidden = true;
    review.hidden = false;
    review.querySelector("div").replaceChildren(...answers);
    review.querySelector("button").hidden = false;
  };
  review.querySelector("button").onclick = () => {
    review.querySelector("div").append(node("p","Local review confirmed."));
    review.querySelector("button").hidden = true;
    byId("demo-start").hidden = false;
  };
  report("provider-state",async () => {
    const [state,settings,reuse] = await Promise.all([request("/api/knowledge-base"),request("/api/ai/status"),request("/api/ai/reuse-settings")]);
    initializeRules(reuse);
    prepareAuthorized();
    knowledge = state;
    for (const name of state.categories) category.add(new Option(name,name));
    category.onchange();
    consent.checked = state.consent;
    consent.disabled = byId("fact-save").disabled = false;
    renderProvider(settings);
    byId("provider-state").textContent = "Connection untested";
    if (!byId("screen-status").textContent) {
      byId("screen-status").textContent = settings.enabled && state.consent ? "AI Ready · connection untested" : "Ready for local review";
    }
    await refreshMemory();
  })();
})();

