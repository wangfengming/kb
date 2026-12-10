# Elasticsearch + IK 中文分词；tag 必须与 compose.yaml 和 IK 插件版本完全一致
FROM elasticsearch:8.19.26

RUN bin/elasticsearch-plugin install --batch \
    https://get.infini.cloud/elasticsearch/analysis-ik/8.19.26

# IK 默认词典切不动内部术语和型号：把行业词放进 custom.dic，长期维护在这里
COPY IKAnalyzer.cfg.xml /usr/share/elasticsearch/config/analysis-ik/IKAnalyzer.cfg.xml
COPY custom.dic /usr/share/elasticsearch/config/analysis-ik/custom/custom.dic
COPY stopword.dic /usr/share/elasticsearch/config/analysis-ik/custom/stopword.dic
