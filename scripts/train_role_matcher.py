"""Offline training and 5-fold CV evaluation for the bge-m3 role matcher.

Encodes resume-only features (stripping offer-outcome sentences to prevent label
leakage) via local Ollama `bge-m3:latest`, benchmarks centroid vs L2-regularized
multinomial logistic regression (exact dual-space Gram formulation for fast pure-
Python training), and exports pure-JSON model weights to
`seed/role_matcher_model.json`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import time
import urllib.request
from collections import Counter, defaultdict

ROLES = ["java", "frontend", "qa", "python", "product_manager", "cs_basic"]
ROLE_NAMES = {
    "java": "Java 后端开发",
    "frontend": "Web 前端开发",
    "qa": "软件测试 / QA 工程师",
    "python": "Python 开发工程师",
    "product_manager": "互联网产品经理",
    "cs_basic": "计算机基础 / 软件工程基础",
}

ROLE_SKILL_LEXICON = {
    "java": [
        "Java", "Spring", "Spring Boot", "Spring Cloud", "MyBatis", "JVM", "JUC",
        "Netty", "Dubbo", "MySQL", "Redis", "Kafka", "RabbitMQ", "RocketMQ",
        "Elasticsearch", "Nacos", "Seata", "Docker", "Kubernetes", "微服务",
        "高并发", "分布式", "Maven", "Zookeeper", "消息队列", "分库分表", "SQL"
    ],
    "frontend": [
        "JavaScript", "TypeScript", "HTML", "CSS", "Vue", "Vue3", "React",
        "Next.js", "Nuxt", "Node.js", "Webpack", "Vite", "Tailwind CSS",
        "Element Plus", "Ant Design", "微信小程序", "uni-app", "Canvas",
        "WebGL", "Three.js", "ECharts", "浏览器原理", "性能优化", "工程化",
        "前端", "Redux", "Pinia", "SSR", "微前端", "Electron"
    ],
    "qa": [
        "测试", "测开", "测试开发", "自动化测试", "接口测试", "性能测试",
        "UI自动化", "Selenium", "Playwright", "Appium", "Pytest", "JMeter",
        "Postman", "LoadRunner", "Charles", "Fiddler", "CI/CD", "Jenkins",
        "质量保障", "测试用例", "缺陷定位", "回归测试", "压测", "白盒测试",
        "黑盒测试", "测试平台", "Linux", "SQL", "Python", "Java"
    ],
    "python": [
        "Python", "FastAPI", "Django", "Flask", "PyTorch", "TensorFlow",
        "Scikit-learn", "Pandas", "NumPy", "SQL", "机器学习", "深度学习",
        "NLP", "CV", "大模型", "LLM", "RAG", "Agent", "LangChain", "LangGraph",
        "Transformers", "vLLM", "CUDA", "推荐算法", "数据分析", "爬虫",
        "异步编程", "Celery", "Docker", "Linux", "向量数据库"
    ],
    "product_manager": [
        "产品设计", "产品经理", "需求分析", "PRD", "原型设计", "Axure",
        "Figma", "墨刀", "用户研究", "竞品分析", "数据分析", "AB测试",
        "A/B实验", "指标体系", "漏斗分析", "留存", "转化率", "商业化",
        "增长", "B端", "C端", "AI产品", "大模型产品", "Prompt", "评测体系",
        "项目管理", "跨团队协作", "SQL", "用户画像", "策略产品"
    ],
    "cs_basic": [
        "C++", "C", "Go", "Golang", "Rust", "数据结构", "算法", "LeetCode",
        "操作系统", "计算机网络", "TCP/IP", "Linux", "多线程", "网络编程",
        "epoll", "数据库", "MySQL", "Redis", "设计模式", "编译原理",
        "分布式系统", "基础架构", "高并发", "Git", "Docker", "系统设计"
    ],
}

OFFER_SENTENCE_RE = re.compile(
    r"[^。！？\n]*(?:最终(?:拿到|斩获|收获|签约|入职|选择|决定去|接了)|已拿(?:到)?.*offer|上岸|意向书|oc|sp\s*offer|ssp)[^。！？\n]*[。！？]?",
    re.I,
)


def build_leak_free_resume_text(record: dict) -> str:
    """Build concise resume-only text without post-hoc offer outcome leakage."""
    cr = record.get("candidate_resume") or {}
    parts = []
    if cr.get("education"):
        parts.append(f"教育：{cr['education'][:80]}")
    if cr.get("major"):
        parts.append(f"专业：{cr['major']}")
    skills = cr.get("skills") or []
    if skills:
        parts.append("技能：" + "、".join(skills[:20]))
    works = cr.get("internships_or_prior_work") or []
    if works:
        w_strs = []
        for w in works[:3]:
            seg = " ".join(x for x in [w.get("position"), w.get("responsibilities")] if x)
            if seg:
                w_strs.append(seg[:90])
        if w_strs:
            parts.append("经历：" + "；".join(w_strs))
    projs = cr.get("projects_or_achievements") or []
    if projs:
        parts.append("项目：" + "；".join(str(p)[:60] for p in projs[:4]))
    raw_summary = cr.get("resume_text") or ""
    cleaned_summary = OFFER_SENTENCE_RE.sub("", raw_summary).strip()
    if cleaned_summary:
        parts.append("概述：" + cleaned_summary[:240])
    return "\n".join(parts)[:700]


def fetch_embeddings(
    texts: list[str],
    ollama_url: str,
    model: str,
    batch_size: int = 8,
    cache_path: str | None = None,
) -> list[list[float]]:
    cache: dict[str, list[float]] = {}
    if cache_path and os.path.exists(cache_path):
        try:
            cache = json.load(open(cache_path, encoding="utf-8"))
        except Exception:
            cache = {}

    keys = [hashlib.md5(f"{model}::{t}".encode("utf-8")).hexdigest() for t in texts]
    missing_indices = [i for i, k in enumerate(keys) if k not in cache]
    if missing_indices:
        url = ollama_url.rstrip("/") + "/api/embed"
        for start in range(0, len(missing_indices), batch_size):
            batch_idx = missing_indices[start : start + batch_size]
            batch_texts = [texts[i] for i in batch_idx]
            req = urllib.request.Request(
                url,
                data=json.dumps({"model": model, "input": batch_texts}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=180) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            embs = payload.get("embeddings") or []
            if len(embs) != len(batch_idx):
                raise RuntimeError(f"Expected {len(batch_idx)} embeddings, got {len(embs)}")
            for idx, v in zip(batch_idx, embs):
                norm = math.sqrt(sum(x * x for x in v)) or 1.0
                cache[keys[idx]] = [x / norm for x in v]
            done = min(start + batch_size, len(missing_indices))
            print(f"  encoded {done}/{len(missing_indices)}...", flush=True)
        if cache_path:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump(cache, f)
    return [cache[k] for k in keys]


def dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def softmax(logits: list[float]) -> list[float]:
    m = max(logits)
    exps = [math.exp(x - m) for x in logits]
    s = sum(exps) or 1.0
    return [e / s for e in exps]


def compute_gram(X: list[list[float]]) -> list[list[float]]:
    n = len(X)
    G = [[0.0] * n for _ in range(n)]
    for i in range(n):
        G[i][i] = dot(X[i], X[i])
        xi = X[i]
        for j in range(i + 1, n):
            v = dot(xi, X[j])
            G[i][j] = v
            G[j][i] = v
    return G


def compute_centroids(X: list[list[float]], y: list[int], num_classes: int) -> list[list[float]]:
    dim = len(X[0])
    sums = [[0.0] * dim for _ in range(num_classes)]
    for vec, label in zip(X, y):
        row = sums[label]
        for j in range(dim):
            row[j] += vec[j]
    centroids = []
    for c in range(num_classes):
        row = sums[c]
        norm = math.sqrt(sum(v * v for v in row)) or 1.0
        centroids.append([v / norm for v in row])
    return centroids


def train_softmax_dual(
    G_tr: list[list[float]],
    y: list[int],
    num_classes: int,
    l2_reg: float = 0.02,
    lr: float = 0.5,
    epochs: int = 160,
    sample_weights: list[float] | None = None,
) -> tuple[list[list[float]], list[float]]:
    """Exact dual-space L2-regularized multinomial logistic regression.

    Parameterizes W_c = sum_j A[c][j] * x_j, so logits_i[c] = sum_j A[c][j] * G[i][j] + b[c],
    and primal gradient descent updates map directly to A[c][i] -= lr * (diff_i + l2 * A[c][i]).
    """
    n = len(y)
    counts = Counter(y)
    class_w = {c: n / (num_classes * max(counts[c], 1)) for c in range(num_classes)}
    sw = sample_weights if sample_weights is not None else [1.0] * n
    eff_w = [class_w[label] * sw[i] for i, label in enumerate(y)]
    total_w = sum(eff_w) or 1.0
    norm_w = [w / total_w for w in eff_w]

    A = [[0.0] * n for _ in range(num_classes)]
    b = [0.0] * num_classes
    vA = [[0.0] * n for _ in range(num_classes)]
    vb = [0.0] * num_classes
    beta = 0.85

    for ep in range(epochs):
        gA = [[0.0] * n for _ in range(num_classes)]
        gb = [0.0] * num_classes
        for i in range(n):
            Gi = G_tr[i]
            logits = [sum(A[c][j] * Gi[j] for j in range(n)) + b[c] for c in range(num_classes)]
            probs = softmax(logits)
            yi = y[i]
            wi = norm_w[i]
            for c in range(num_classes):
                diff = (probs[c] - (1.0 if c == yi else 0.0)) * wi
                gA[c][i] = diff
                gb[c] += diff
        step_lr = lr / (1.0 + 0.008 * ep)
        for c in range(num_classes):
            vb[c] = beta * vb[c] + gb[c]
            b[c] -= step_lr * vb[c]
            Ac = A[c]
            gAc = gA[c]
            vAc = vA[c]
            for i in range(n):
                grad = gAc[i] + l2_reg * Ac[i]
                vAc[i] = beta * vAc[i] + grad
                Ac[i] -= step_lr * vAc[i]
    return A, b


def predict_from_dual(
    G_val_tr: list[list[float]], A: list[list[float]], b: list[float]
) -> list[list[float]]:
    num_classes = len(A)
    n_tr = len(A[0])
    out = []
    for row in G_val_tr:
        logits = [sum(A[c][j] * row[j] for j in range(n_tr)) + b[c] for c in range(num_classes)]
        out.append(softmax(logits))
    return out


def dual_to_primal_weights(A: list[list[float]], X: list[list[float]]) -> list[list[float]]:
    num_classes = len(A)
    n = len(X)
    dim = len(X[0])
    W = [[0.0] * dim for _ in range(num_classes)]
    for c in range(num_classes):
        Ac = A[c]
        Wc = W[c]
        for i in range(n):
            a_ci = Ac[i]
            if a_ci == 0.0:
                continue
            xi = X[i]
            for d in range(dim):
                Wc[d] += a_ci * xi[d]
    return W


def predict_probs_centroid(X: list[list[float]], centroids: list[list[float]], scale: float = 12.0) -> list[list[float]]:
    return [softmax([dot(c, xi) * scale for c in centroids]) for xi in X]


def eval_predictions(y_true: list[int], probs: list[list[float]], num_classes: int) -> dict:
    n = len(y_true)
    top1 = 0
    top2 = 0
    cm = [[0] * num_classes for _ in range(num_classes)]
    for yt, pr in zip(y_true, probs):
        ranked = sorted(range(num_classes), key=lambda c: pr[c], reverse=True)
        yp = ranked[0]
        cm[yt][yp] += 1
        if yp == yt:
            top1 += 1
        if yt in ranked[:2]:
            top2 += 1
    per_role_f1 = {}
    f1s = []
    for c in range(num_classes):
        tp = cm[c][c]
        fp = sum(cm[r][c] for r in range(num_classes) if r != c)
        fn = sum(cm[c][k] for k in range(num_classes) if k != c)
        prec = tp / (tp + fp) if (tp + fp) else 0.0
        rec = tp / (tp + fn) if (tp + fn) else 0.0
        f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
        per_role_f1[ROLES[c]] = round(f1, 4)
        f1s.append(f1)
    return {
        "n": n,
        "top1Accuracy": round(top1 / n, 4) if n else 0.0,
        "top2Accuracy": round(top2 / n, 4) if n else 0.0,
        "macroF1": round(sum(f1s) / num_classes, 4),
        "perRoleF1": per_role_f1,
        "confusionMatrix": cm,
    }


def make_stratified_folds(y: list[int], n_folds: int = 5) -> list[list[int]]:
    by_class: dict[int, list[int]] = defaultdict(list)
    for idx, label in enumerate(y):
        by_class[label].append(idx)
    folds = [[] for _ in range(n_folds)]
    for label in sorted(by_class):
        for i, idx in enumerate(by_class[label]):
            folds[i % n_folds].append(idx)
    return folds


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", default="/home/mr_huo/resume-job-dataset/resume_job_dataset.jsonl")
    parser.add_argument("--ollama-url", default="http://172.18.0.2:11434")
    parser.add_argument("--model", default="bge-m3:latest")
    parser.add_argument("--cache", default="/tmp/bge_m3_role_train_cache.json")
    parser.add_argument("--output", default="/home/mr_huo/ai-interview-backend/seed/role_matcher_model.json")
    args = parser.parse_args()

    all_rows = [json.loads(l) for l in open(args.dataset, encoding="utf-8") if l.strip()]
    real_rows = [r for r in all_rows if r["data_origin"] == "community_real" and r["project_role"] in ROLES]
    syn_rows = [r for r in all_rows if r["data_origin"] == "open_dataset_synthetic" and r["project_role"] in ROLES]

    print(
        f"Loaded real_6roles={len(real_rows)} "
        f"(nowcoder_live={sum(1 for r in real_rows if r['source_platform']=='nowcoder_live')}), "
        f"faircv_6roles={len(syn_rows)}",
        flush=True,
    )
    print("Real class counts:", dict(Counter(r["project_role"] for r in real_rows)), flush=True)

    t0 = time.time()
    all_selected = real_rows + syn_rows
    texts = [build_leak_free_resume_text(r) for r in all_selected]
    print(f"Encoding {len(texts)} resumes via {args.ollama_url} ({args.model})...", flush=True)
    X_all = fetch_embeddings(texts, args.ollama_url, args.model, batch_size=8, cache_path=args.cache)
    n_real = len(real_rows)
    X_real = X_all[:n_real]
    X_syn = X_all[n_real:]
    y_real = [ROLES.index(r["project_role"]) for r in real_rows]
    y_syn = [ROLES.index(r["project_role"]) for r in syn_rows]
    is_nc_live = [r["source_platform"] == "nowcoder_live" for r in real_rows]
    print(f"Encoded all embeddings (dim={len(X_all[0])}) in {time.time() - t0:.2f}s", flush=True)

    t1 = time.time()
    G_all = compute_gram(X_all)
    print(f"Computed {len(X_all)}x{len(X_all)} Gram matrix in {time.time() - t1:.2f}s", flush=True)

    folds = make_stratified_folds(y_real, n_folds=5)
    num_classes = len(ROLES)

    configs = [
        ("centroid_real_only", "centroid", 0.0, 0.0),
        ("softmax_real_l2=0.002", "softmax", 0.002, 0.0),
        ("softmax_real_l2=0.01", "softmax", 0.01, 0.0),
        ("softmax_real_l2=0.03", "softmax", 0.03, 0.0),
        ("softmax_real_l2=0.08", "softmax", 0.08, 0.0),
        ("softmax_real+syn0.3_l2=0.01", "softmax", 0.01, 0.3),
        ("softmax_real+syn0.5_l2=0.01", "softmax", 0.01, 0.5),
        ("softmax_real+syn0.3_l2=0.03", "softmax", 0.03, 0.3),
        ("hybrid_real_l2=0.01", "hybrid", 0.01, 0.0),
        ("hybrid_real+syn0.3_l2=0.01", "hybrid", 0.01, 0.3),
    ]

    best_cfg = None
    best_score = -1.0
    best_metrics = None
    best_nc_metrics = None

    print("\n=== Stratified 5-Fold CV Results (evaluated strictly on REAL samples) ===", flush=True)
    for name, mode, l2_reg, syn_weight in configs:
        oof_probs = [None] * n_real
        for val_idx in folds:
            val_set = set(val_idx)
            tr_idx = [i for i in range(n_real) if i not in val_set]
            tr_y = [y_real[i] for i in tr_idx]
            tr_w = [1.0] * len(tr_idx)
            if syn_weight > 0:
                syn_idx = list(range(n_real, len(X_all)))
                tr_idx = tr_idx + syn_idx
                tr_y = tr_y + y_syn
                tr_w = tr_w + [syn_weight] * len(syn_idx)

            tr_X = [X_all[i] for i in tr_idx]
            va_X = [X_all[i] for i in val_idx]

            if mode == "centroid":
                cents = compute_centroids(tr_X, tr_y, num_classes)
                preds = predict_probs_centroid(va_X, cents)
            else:
                G_tr = [[G_all[i][j] for j in tr_idx] for i in tr_idx]
                G_vt = [[G_all[i][j] for j in tr_idx] for i in val_idx]
                A, b = train_softmax_dual(G_tr, tr_y, num_classes, l2_reg=l2_reg, sample_weights=tr_w)
                p_sm = predict_from_dual(G_vt, A, b)
                if mode == "softmax":
                    preds = p_sm
                else:
                    cents = compute_centroids(tr_X, tr_y, num_classes)
                    p_ce = predict_probs_centroid(va_X, cents)
                    preds = [[0.7 * a + 0.3 * c for a, c in zip(ps, pc)] for ps, pc in zip(p_sm, p_ce)]

            for idx, pr in zip(val_idx, preds):
                oof_probs[idx] = pr

        m_all = eval_predictions(y_real, oof_probs, num_classes)
        nc_y = [y_real[i] for i in range(n_real) if is_nc_live[i]]
        nc_p = [oof_probs[i] for i in range(n_real) if is_nc_live[i]]
        m_nc = eval_predictions(nc_y, nc_p, num_classes)

        print(
            f"  {name:28s} | ALL(144) Top1={m_all['top1Accuracy']:.3f} Top2={m_all['top2Accuracy']:.3f} MacroF1={m_all['macroF1']:.3f}"
            f" | NC_LIVE(109) Top1={m_nc['top1Accuracy']:.3f} Top2={m_nc['top2Accuracy']:.3f} MacroF1={m_nc['macroF1']:.3f}",
            flush=True,
        )
        score = m_all["macroF1"] * 0.6 + m_nc["macroF1"] * 0.4
        if score > best_score:
            best_score = score
            best_cfg = (name, mode, l2_reg, syn_weight)
            best_metrics = m_all
            best_nc_metrics = m_nc

    name, mode, l2_reg, syn_weight = best_cfg
    print(f"\nSelected best config: {name}", flush=True)
    print("Per-role F1 (all 144 real):", best_metrics["perRoleF1"], flush=True)
    print("Per-role F1 (109 nowcoder_live):", best_nc_metrics["perRoleF1"], flush=True)
    print("Confusion matrix (rows=true, cols=pred, order=" + ",".join(ROLES) + "):", flush=True)
    for r_idx, row in enumerate(best_metrics["confusionMatrix"]):
        print(f"  {ROLES[r_idx]:16s}: {row}", flush=True)

    full_idx = list(range(n_real)) + (list(range(n_real, len(X_all))) if syn_weight > 0 else [])
    full_X = [X_all[i] for i in full_idx]
    full_y = [y_real[i] for i in range(n_real)] + (y_syn if syn_weight > 0 else [])
    full_w = [1.0] * n_real + ([syn_weight] * len(X_syn) if syn_weight > 0 else [])
    G_full = [[G_all[i][j] for j in full_idx] for i in full_idx]

    centroids = compute_centroids(full_X, full_y, num_classes)
    A_full, b_full = train_softmax_dual(
        G_full, full_y, num_classes, l2_reg=l2_reg if l2_reg > 0 else 0.01, sample_weights=full_w
    )
    W_full = dual_to_primal_weights(A_full, full_X)

    def r6(vec):
        return [round(v, 6) for v in vec]

    artifact = {
        "version": "1.0.0",
        "trainedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "embeddingModel": args.model,
        "embeddingDim": len(X_all[0]),
        "inferenceMode": mode,
        "softmaxWeight": 0.7 if mode == "hybrid" else (1.0 if mode == "softmax" else 0.0),
        "centroidWeight": 0.3 if mode == "hybrid" else (0.0 if mode == "softmax" else 1.0),
        "centroidScale": 12.0,
        "roles": ROLES,
        "roleNames": ROLE_NAMES,
        "weights": [r6(row) for row in W_full],
        "bias": r6(b_full),
        "centroids": {ROLES[i]: r6(centroids[i]) for i in range(num_classes)},
        "roleSkillLexicon": ROLE_SKILL_LEXICON,
        "trainingConfig": {
            "configName": name,
            "l2Reg": l2_reg,
            "syntheticTrainWeight": syn_weight,
            "realSamples": n_real,
            "nowcoderLiveSamples": sum(is_nc_live),
            "syntheticSamplesUsed": len(X_syn) if syn_weight > 0 else 0,
        },
        "metrics": {
            "cvFolds": 5,
            "allReal": best_metrics,
            "nowcoderLive": best_nc_metrics,
        },
    }

    os.makedirs(os.path.dirname(args.output), exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(artifact, f, ensure_ascii=False, separators=(",", ":"))
    print(f"\nExported model artifact to {args.output} ({os.path.getsize(args.output)/1024:.1f} KB)", flush=True)


if __name__ == "__main__":
    main()
