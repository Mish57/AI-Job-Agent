import os
import sys
import time

from analyzer import ResumeAnalyzer
from searcher import JobSearcher 
from applier import JobApplier

def run_agent():
    # 1. Initialize Components
    script_dir = os.path.dirname(os.path.abspath(__file__))
    resume_path = os.path.join(script_dir, "resume/resumee.pdf")
    if not os.path.exists(resume_path):
        print(f"❌ Resume not found at {resume_path}.")
        return

    # Enter your verified contact details and, optionally, a cover letter you have reviewed.
    user_data = {
        "first_name": "Ghanisht",
        "last_name": "Mehta",
        "email": "ghanishttmehta@gmail.com",
        "phone": "9466182363",
        "cover_letter": "",
    }
    if not all(user_data[field].strip() for field in ("first_name", "last_name", "email", "phone")):
        print("Add your verified contact details in app.py before running live applications.")
        return

    analyzer = ResumeAnalyzer(resume_path)
    searcher = JobSearcher() 
    applier = JobApplier(use_tor=False)

    # 2. Analyze Resume
    print("🔍 Analyzing your resume...")
    analysis = analyzer.analyze()
    print(f"✅ Found skills: {', '.join(analysis['top_skills'])}")
    primary_role = "Data Scientist"

    # 3. Search for Jobs
    print("🏹 Opening Hunting Grounds...")
    jobs = searcher.search_jobs(primary_role, "India") 

    try:
        # 4. Autonomous Loop
        applied_count = 0
        for job in jobs:
            try:
                # 5. AUTO-APPLY (No manual intervention)
                print(f"\n⚡ AUTONOMOUS ATTEMPT: {job['title']}")
                success = applier.apply_to_job(job['url'], resume_path, user_data=user_data)
                
                if success:
                    applied_count += 1
                    print(f"📈 Total Applied so far: {applied_count}")
                
                # Short rest to look human
                print("😴 Resting for 5 seconds...")
                time.sleep(5)

                if applied_count >= 20:
                    print("🏆 Daily Goal Reached! Stopping.")
                    break

            except Exception as e:
                print(f"❌ Critical loop error: {e}. Moving to next.")
    finally:
        applier.stop_session()

if __name__ == "__main__":
    run_agent()
