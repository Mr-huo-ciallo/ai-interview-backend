import re

from services import role_matcher


SKILL_CATALOG = [
    "Java", "Python", "JavaScript", "TypeScript", "Vue", "React", "Node.js",
    "Spring Boot", "Spring", "MySQL", "Redis", "Docker", "Kubernetes", "Git",
    "Linux", "FastAPI", "SQL", "HTML", "CSS", "Nginx", "Kafka", "RabbitMQ",
    "机器学习", "数据分析", "产品设计", "测试", "自动化测试"
]


SKILL_CATALOG = list(dict.fromkeys(SKILL_CATALOG + [skill for skills in role_matcher.load_model()["roleSkillLexicon"].values() for skill in skills]))


ALIASES = {
    "Vue": ["Vue 3", "Vue3", "Vue.js"], "React": ["React.js"],
    "TypeScript": ["TS"], "JavaScript": ["JS"], "Spring Boot": ["SpringBoot"],
    "Kubernetes": ["K8s"], "大模型": ["LLM", "大语言模型", "Qwen", "Qwen3", "GPT"],
}
PARENTS = {"LoRA": ["深度学习", "大模型"], "PyTorch": ["深度学习", "大模型"],
           "Transformers": ["深度学习", "大模型"], "Transformer": ["深度学习", "大模型"],
           "Docker Compose": ["Docker"], "SQLAlchemy": ["Python", "SQL"],
           "Playwright": ["自动化测试"], "Selenium": ["自动化测试"],
           "FastAPI": ["Python"], "Django": ["Python"], "Flask": ["Python"]}
SKILL_CATALOG = list(dict.fromkeys(SKILL_CATALOG + list(ALIASES) + list(PARENTS) +
                                   [x for values in PARENTS.values() for x in values] +
                                   role_matcher.INFRA_SKILLS + [x for p in role_matcher.ROLE_PROFILES.values() for x in p['coreSkills'] + p['ecosystemSkills']]))


def extract_skills(text: str):
    normalized = (text or '').lower()
    result = []
    alias_names = {alias.casefold(): canonical for canonical, aliases in ALIASES.items() for alias in aliases}
    for skill in SKILL_CATALOG:
        if skill.casefold() in alias_names or any(existing.casefold() == skill.casefold() for existing in result):
            continue
        if any(role_matcher._contains(normalized, alias) for alias in [skill] + ALIASES.get(skill, [])):
            result.append(skill)
    for skill, parents in PARENTS.items():
        if skill in result:
            for parent in parents:
                if parent not in result:
                    result.append(parent)
    return result


def score_job_match(resume: dict | None, job: dict, embedding_context=None):
    resume_skills = extract_skills(" ".join([resume.get("resumeText", ""), " ".join(resume.get("skills") or []), role_matcher._fact_text(resume.get("facts") or {})])) if resume else []
    source_text = " ".join([
        job.get("requiredSkills", ""), job.get("description", ""), job.get("title", "")
    ])
    required = extract_skills(source_text)
    if job.get("requiredSkills"):
        required = list(dict.fromkeys(required + extract_skills(job["requiredSkills"])))
    matched = [skill for skill in required if skill in resume_skills]
    missing = [skill for skill in required if skill not in resume_skills]
    target_role = (resume.get("targetRole", "") if resume else "").lower()
    title = job.get("title", "").lower()
    role_bonus = 10 if target_role and (target_role in title or title in target_role) else 0
    if not resume:
        score = 0
    elif required:
        nice = set()
        nice_section = False
        for line in (job.get("description") or "").splitlines():
            if re.search(r"加分项|优先|了解|nice.to.have", line, re.I):
                nice_section = True
            elif re.search(r"任职要求|必须|必备|岗位要求", line):
                nice_section = False
            if nice_section:
                nice.update(extract_skills(line))
        explicit = set(extract_skills(job.get("requiredSkills") or ""))
        weights = {skill: (1.0 if skill in explicit or skill not in nice else 0.25) * (0.35 if skill in role_matcher.INFRA_SKILLS else 1.0) for skill in required}
        score = min(95, round(sum(weights[s] for s in matched) / sum(weights.values()) * 85 + role_bonus))
    else:
        score = min(80, 45 + role_bonus + min(len(resume_skills) * 3, 25))
    resume_embedding = job_embedding = None
    if resume:
        if embedding_context is None:
            segments = role_matcher.resume_segments(resume)
            vectors = role_matcher.embed_texts([part['text'] for part in segments] + [role_matcher.job_text(job)])
            embedding_context = [role_matcher.weighted_resume_vector(segments, vectors[:-1]), vectors[-1]] if vectors and segments else None
        if embedding_context:
            resume_embedding, job_embedding = embedding_context
    job_content = role_matcher.job_text(job)
    resume_probs = role_matcher.role_probabilities(resume.get("resumeText", ""), resume.get("targetRole", ""), resume_embedding)[0] if resume else None
    job_probs = role_matcher.role_probabilities(job_content, embedding=job_embedding)[0] if job_content else None
    resume_role = max(resume_probs, key=resume_probs.get) if resume_probs else None
    job_role = max(job_probs, key=job_probs.get) if job_probs else None
    ai_title = re.compile(r"大模型|大语言模型|\bllm\b|\bai\s*(?:工程师|应用|engineer)\b|人工智能.*(?:开发|工程师)", re.I)
    if ai_title.search(job.get("title", "")):
        job_role = "ai_engineer"
    if resume and ai_title.search(resume.get("targetRole", "")):
        resume_role = "ai_engineer"
    skill_score = score
    alignment = 0
    if resume_probs and job_probs:
        roles = role_matcher.load_model()["roles"]
        overlap = role_matcher.cosine_similarity([resume_probs[role] for role in roles], [job_probs[role] for role in roles])
        relative_job_role = resume_probs.get(job_role, 0) / max(resume_probs.values())
        alignment = max(0, min(100, round(100 * (0.8 * overlap + 0.2 * relative_job_role))))
    hybrid = resume_embedding is not None and job_embedding is not None
    if hybrid:
        cosine = role_matcher.cosine_similarity(resume_embedding, job_embedding)
        semantic = max(0, min(100, round((cosine - 0.30) / 0.55 * 100)))
    elif resume and job_content:
        skill_overlap = len(matched) / len(required) if required else 0
        semantic = round(60 * skill_overlap + 0.4 * alignment)
    else:
        semantic = 0
    if hybrid:
        score = round(skill_score * 0.5 + alignment * 0.2 + semantic * 0.3)
    return {
        "source": "hybrid_embedding" if hybrid else "rule_fallback",
        "inferredResumeRole": resume_role,
        "inferredJobRole": job_role,
        "breakdown": {"skillScore": skill_score, "roleAlignmentScore": alignment, "semanticScore": semantic},
        "score": score,
        "matchedSkills": matched,
        "missingSkills": missing,
        "requiredSkills": required,
        "reason": ("已综合技能命中、岗位方向契合度与简历-JD 语义相似度计算匹配度。" if hybrid else "已根据扩展技能词库与岗位方向规则计算匹配度。") if resume else "请先在驾驶舱保存简历，系统才能计算匹配度。"
    }


def build_job_preparation(resume: dict, job: dict, match: dict):
    missing_skills = match.get("missingSkills", [])
    matched_skills = match.get("matchedSkills", [])
    title = job.get("title", "目标职位")
    resume_actions = []

    if matched_skills:
        resume_actions.append(
            f"在简历项目经历中突出 {'、'.join(matched_skills[:3])}，写清使用场景、个人职责和量化结果。"
        )
    if missing_skills:
        resume_actions.append(
            f"若有真实项目或学习成果，可补充 {'、'.join(missing_skills[:3])} 的相关经历；没有经历时不要虚构。"
        )
    if not resume_actions:
        resume_actions.append("将每段项目经历改写为“背景—职责—行动—结果”，并为结果补充可验证的数据。")

    interview_focus = missing_skills[:3] or matched_skills[:3] or ["岗位核心业务", "项目经历", "技术选型"]
    return {
        "source": "rule",
        "summary": f"{title} 当前匹配度为 {match.get('score', 0)} 分。优先补足职位明确要求的技能证据，再准备可量化的项目案例。",
        "resumeActions": resume_actions,
        "interviewFocus": [f"准备 {skill} 的应用场景、实现细节、边界条件和复盘案例。" for skill in interview_focus],
        "nextActions": [
            "确认职位要求与个人经历是否真实对应，再决定是否投递。",
            "按以上简历建议创建一个仅针对该职位的简历副本。",
            "进入模拟面试，围绕目标职位完成一次专项练习。"
        ]
    }


def build_daily_action_plan(resume: dict | None, jobs: list[dict]):
    actions = []
    if not resume:
        actions.append({
            "priority": "high",
            "title": "完成简历画像",
            "description": "粘贴并保存简历文本，让 Agent 能按真实技能评估每个职位。",
            "jobId": None
        })

    interviewing = [job for job in jobs if job.get("applicationStatus") == "interviewing"]
    for job in interviewing[:2]:
        actions.append({
            "priority": "high",
            "title": f"准备 {job['company']} · {job['title']} 面试",
            "description": "生成该职位的申请准备清单，并针对缺失技能完成一次专项模拟面试。",
            "jobId": job["id"]
        })

    saved_jobs = [job for job in jobs if job.get("applicationStatus") == "saved"]
    high_match_saved = sorted(saved_jobs, key=lambda job: job.get("match", {}).get("score", 0), reverse=True)
    for job in high_match_saved[:2]:
        score = job.get("match", {}).get("score", 0)
        missing = job.get("match", {}).get("missingSkills", [])
        if score >= 65:
            description = "核对简历中是否有真实项目证据，再创建该职位专用简历副本并决定是否投递。"
        elif missing:
            description = f"优先补充或学习 {'、'.join(missing[:2])} 的真实案例，再决定是否投递。"
        else:
            description = "先生成申请准备建议，补强项目表达和量化结果。"
        actions.append({
            "priority": "medium",
            "title": f"处理收藏职位：{job['title']}",
            "description": description,
            "jobId": job["id"]
        })

    if not jobs:
        actions.append({
            "priority": "medium",
            "title": "录入目标职位",
            "description": "添加 3 个真实感兴趣的职位，建立可比较的求职优先级。",
            "jobId": None
        })
    if not actions:
        actions.append({
            "priority": "low",
            "title": "复盘当前求职进度",
            "description": "更新职位状态，并针对近期目标岗位完成一次模拟面试。",
            "jobId": None
        })

    actions = actions[:4]
    high_count = sum(1 for action in actions if action["priority"] == "high")
    return {
        "source": "rule",
        "summary": f"今日共有 {len(actions)} 项行动，其中 {high_count} 项高优先级。优先处理正在推进的机会和匹配度较高的收藏职位。",
        "actions": actions
    }


def build_job_interview_questions(job: dict, match: dict):
    matched = match.get("matchedSkills", [])
    missing = match.get("missingSkills", [])
    focus = (matched + missing)[:3] or [job.get("title", "目标岗位")]
    primary_skill = focus[0]
    secondary_focus = "、".join(missing[:2]) if missing else "业务理解与协作"
    company = job.get("company", "目标公司")
    title = job.get("title", "目标职位")
    common_tags = ",".join(dict.fromkeys(focus[:4]))
    raw_questions = [
        (
            "project",
            "medium",
            f"请介绍一段与你申请 {company} 的 {title} 最相关的项目经历：你的职责、关键实现和结果分别是什么？",
            f"{primary_skill}；个人职责；关键实现；量化结果",
            "项目背景与职责清晰；能说明关键方案与可验证结果",
            "深入核实个人贡献边界、技术或业务难点及结果指标",
        ),
        (
            "technical",
            "medium",
            f"结合真实经历，说明你如何使用 {primary_skill} 解决具体问题；请补充技术选型和效果验证。",
            f"{primary_skill}；问题背景；方案选型；效果验证",
            "原理与选型依据清晰；有真实落地验证",
            f"追问 {primary_skill} 的底层机制、替代方案对比与监控验证",
        ),
        (
            "scenario",
            "hard",
            f"如果 {company} 的线上核心功能出现性能或稳定性问题，你会如何定位、处理并验证结果？",
            "排查顺序；监控定位；止损与修复方案；回归验证",
            "排查逻辑严谨；兼顾快速止损、根因定位与长效预防",
            "追问高并发或极端故障下的降级策略与复盘改进措施",
        ),
        (
            "technical",
            "hard",
            f"针对 {primary_skill}，请说明一个边界条件、风险点或性能权衡，以及你的应对方案。",
            f"{primary_skill}；边界条件；风险控制；方案取舍",
            "能识别潜在风险与权衡依据；应对方案可落地",
            "追问实际踩坑案例、容错机制与成本收益权衡",
        ),
        (
            "project",
            "medium",
            f"该职位还关注 {secondary_focus}，你会如何基于真实经历证明自己的学习和交付能力？",
            f"{secondary_focus}；学习迁移；跨团队协作；交付结果",
            "结合真实案例说明迁移学习与协作推进能力，不空泛表态",
            "追问具体推动过程、遇到的阻力与最终交付效果",
        ),
    ]
    return [
        {
            "id": f"job-{job['id']}-{index + 1}",
            "type": question_type,
            "difficulty": difficulty,
            "content": content,
            "tags": common_tags,
            "keyPoints": key_points,
            "scoringFocus": scoring_focus,
            "followupFocus": followup_focus,
            "referenceAnswerBasic": f"围绕{key_points.replace('；', '、')}展开说明，并结合真实案例给出可验证的结果。",
        }
        for index, (question_type, difficulty, content, key_points, scoring_focus, followup_focus) in enumerate(raw_questions)
    ]


CITY_KEYWORDS = [
    "北京", "上海", "深圳", "广州", "杭州", "成都", "南京", "武汉",
    "苏州", "西安", "重庆", "天津", "长沙", "厦门", "青岛", "远程",
]


def parse_job_jd_rule(raw_text: str, source_url: str = "") -> dict:
    text = (raw_text or "").strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]

    title = ""
    company = ""
    for line in lines[:8]:
        title_match = re.search(r"(?:职位名称|岗位名称|招聘岗位|岗位|职位)[：:]\s*(.+)", line)
        if title_match and not title:
            title = title_match.group(1).strip()[:120]
            continue
        company_match = re.search(r"(?:公司名称|招聘公司|公司|企业)[：:]\s*(.+)", line)
        if company_match and not company:
            company = company_match.group(1).strip()[:120]

    if not title and lines:
        title = lines[0][:120]
    if not company and len(lines) >= 2:
        candidate = lines[1]
        if len(candidate) <= 40 and not re.search(r"[。！？!?]", candidate):
            company = candidate

    salary_match = re.search(
        r"(\d+(?:\.\d+)?\s*[-~～至]\s*\d+(?:\.\d+)?\s*[kKwW万](?:·\d+薪)?)",
        text,
    )
    salary = salary_match.group(1).replace(" ", "") if salary_match else ""

    location = ""
    for city in CITY_KEYWORDS:
        if city in text:
            location = city
            break

    skills = extract_skills(text)
    responsibilities = []
    must_have = []
    nice_to_have = []
    section = ""
    for line in lines:
        if re.search(r"(岗位职责|工作职责|职责描述|你将负责)", line):
            section = "resp"
            continue
        if re.search(r"(任职要求|岗位要求|职位要求|硬性要求|基本要求)", line):
            section = "must"
            continue
        if re.search(r"(加分项|优先条件|优先考虑)", line):
            section = "nice"
            continue
        cleaned = re.sub(r"^(?:[\d一二三四五六七八九十]+[、.．)\s]+|[-•*·]\s*)", "", line).strip()
        if len(cleaned) < 4:
            continue
        if section == "resp" and len(responsibilities) < 5:
            responsibilities.append(cleaned)
        elif section == "must" and len(must_have) < 5:
            must_have.append(cleaned)
        elif section == "nice" and len(nice_to_have) < 4:
            nice_to_have.append(cleaned)

    return {
        "source": "rule",
        "title": title,
        "company": company,
        "location": location,
        "salary": salary,
        "requiredSkills": "、".join(skills),
        "description": text[:2000],
        "sourceUrl": (source_url or "").strip(),
        "responsibilities": responsibilities,
        "mustHave": must_have,
        "niceToHave": nice_to_have,
    }
