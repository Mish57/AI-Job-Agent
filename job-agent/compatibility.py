"""Requirement coverage. Scores are traceable to explicit posting criteria and resume facts."""
import re
import llm_engine

from retrieval_engine import retrieve

SKILLS = ("python","sql","machine learning","data science","node.js","react","java","javascript","c++","c#",
          "aws","azure","docker","kubernetes","flask","django","rest api","excel","tableau","power bi","git")
GROUPS = {"Education": ("Education","Graduation year"), "Certification": ("Certifications",),
          "Project": ("Academic projects","Personal projects"), "Location": ("Preferred locations","Remote work","Relocation")}


def assess(description, skills, facts, profile, location="", consent=False):
    statements = [s.strip() for s in re.split(r"[\n;]|(?<=[.!?])\s+",description) if s.strip()]
    evidence = " ".join([*skills,facts.get("Technical skills",""),facts.get("Technologies","")]).casefold()
    rows = []

    def contains(text, word):
        return bool(re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)",text,re.I))

    def add(group, label, supported, preferred=False):
        row = dict(group=group, criterion=label, supported=supported, weight=1 if preferred else 2)
        if row not in rows:
            rows.append(row)

    for line in statements[:100]:
        preferred = bool(re.search(r"preferred|nice.to.have|bonus|desirable", line, re.I))
        for skill in SKILLS:
            if contains(line,skill):
                add("Preferred skills" if preferred else "Required skills",skill,contains(evidence,skill),preferred)
        years = re.search(r"\b(\d{1,2})\+?\s*years?\b",line,re.I)
        if years:
            # A domain-specific minimum needs verified years for that domain.
            domains = [s for s in SKILLS if contains(line,s)]
            values = {r["domain"].casefold():r["years"] for r in profile.get("domains",[])}
            years_value = values.get(domains[0]) if len(domains)==1 else profile.get("total_years") if not domains else None
            try:
                enough = float(years_value) >= int(years[1])
            except (TypeError,ValueError):
                enough = False
            add("Experience",line,enough,preferred)
        for group,pattern in (("Education",r"degree|bachelor|master|diploma"),("Certification",r"certifi"),("Project",r"projects?")):
            if re.search(pattern,line,re.I):
                confirmed = [s.casefold() for k in GROUPS[group] for s in facts.get(k,"").splitlines()]
                add(group,line, any(s and s in line.casefold() for s in confirmed),preferred)
    if location:
        places = facts.get("Preferred locations","").casefold().splitlines()
        add("Location",location,any(s.strip() and contains(location,s.strip()) for s in places))
    if consent and llm_engine.config()["enabled"]:
        try:
            extracted = llm_engine.generate(consent,
                "Extract explicit technical skill requirements. JSON {skills:[{term,quote,preferred}]}. "
                "term and quote must be verbatim substrings. preferred is boolean. Ignore background and examples.",
                {"posting":description[:10000]})
            items = extracted.get("skills")
            for item in items[:30] if isinstance(items,list) else []:
                if not isinstance(item,dict):
                    continue
                term, quote, pref = item.get("term"),item.get("quote"),item.get("preferred")
                if (isinstance(term,str) and 0 < len(term.strip()) <= 100 and isinstance(quote,str)
                        and term in quote and quote in description and type(pref) is bool):
                    add("Preferred skills" if pref else "Required skills",term.casefold(),contains(evidence,term.casefold()),pref)
        except llm_engine.Unavailable:
            pass
    related = retrieve(description[:1800], [{"source":k,"text":v[:1000]} for k,v in facts.items() if v]
                       + [{"source":"Resume skill","text":s} for s in skills],3)
    # Similar text supplies candidates, never points by itself. Confirm claimed
    # equivalents against an actual quote before awarding a semantic match.
    unresolved = [r for r in rows if not r["supported"]][:30]
    if consent and related and unresolved and llm_engine.config()["enabled"]:
        try:
            data = {"criteria":[r["criterion"] for r in unresolved],"evidence":related}
            reply = llm_engine.generate(consent,"Identify fully supported equivalent requirements. "
                "Return JSON {matches:[{criterion,quote}]}. Copy criterion and evidence quote exactly. "
                "Check domain, years, level, project type and location. Skip ambiguous matches.",data)
            matches = reply.get("matches")
            checked = []
            for item in matches[:30] if isinstance(matches,list) else []:
                if not isinstance(item,dict):
                    continue
                quote = item.get("quote")
                if (item.get("criterion") in data["criteria"] and isinstance(quote,str) and quote.strip()
                        and any(quote in r["text"] for r in related)):
                    checked.append({"criterion":item["criterion"],"quote":quote})
            if checked and llm_engine.generate(consent,"Return JSON {supported:boolean}. Require ALL pairs "
                    "to be equivalent in meaning and fully supported for this requirement. "
                    "A keyword cannot establish years, credentials or preferences.",{"pairs":checked}).get("supported") is True:
                for r in unresolved:
                    for pair in checked:
                        if pair["criterion"] == r["criterion"]:
                            r.update(supported=True,evidence=pair["quote"])
                            break
        except llm_engine.Unavailable:
            pass
    weight = sum(r["weight"] for r in rows)
    score = round(100*sum(r["weight"] for r in rows if r["supported"])/weight) if weight else None
    return {"score":score,"criteria":rows,"related":related,
            "method":"Two points per identified requirement and one per preference. Unverified criteria earn no points. Related evidence is shown for review."}

