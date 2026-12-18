package cn.kb.common;

import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties("kb.search")
public record SearchSettings(int embeddingTopK, int keywordTopK, int rrfK, int minChars,
                             double minSimilarity, int rerankMinCandidates, int rerankTopN,
                             double rerankScoreFloor, double rerankWeakScore, double rerankTimeoutSeconds,
                             int maxPerDoc, int contextK, int followUpSpan) {}
