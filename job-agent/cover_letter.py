import os

class CoverLetterGenerator:
    def grounded_draft(self, company, title, description, evidence, consent):
        import llm_engine
        if not consent or not evidence:
            return None
        data = {"company":company, "title":title, "description":description[:3000], "evidence":evidence}
        try:
            draft = llm_engine.generate(consent,
                "Write a concise cover letter body addressed to this job. Return JSON {body:string}. "
                "Only use the provided evidence. Resume keywords do not prove professional experience. Omit signature.", data).get("body")
            if not isinstance(draft,str) or not 10 <= len(draft.strip()) <= 5000:
                return None
            check = llm_engine.generate(consent, "Check every applicant claim against the evidence. "
                "Check company and role. Return JSON {supported:boolean}. Reject unsupported inferences.",
                {**data, "draft":draft})
            if check.get("supported") is True:
                return draft.strip() + "\n\n" + self.user_name
        except llm_engine.Unavailable:
            pass
        return None

    def __init__(self, user_name, skills):
        self.user_name = user_name
        self.skills = skills

    def generate(self, job_title, company_name, job_desc):
        """Generates a tailored cover letter."""
        # Simple Template (AI-Ready)
        letter = f"""
Hi Hiring Manager at {company_name},

I am excited to apply for the {job_title} role. 

With my experience in {', '.join(self.skills)}, I am confident I can contribute effectively to your team. 

In my previous projects, I have worked extensively on similar challenges mentioned in your job description:
"{job_desc[:100]}..."

Looking forward to discussing how my skills align with your needs.

Best regards,
{self.user_name}
"""
        return letter
