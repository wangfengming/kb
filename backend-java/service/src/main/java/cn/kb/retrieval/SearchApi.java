package cn.kb.retrieval;

import cn.kb.common.HttpError;
import cn.kb.common.Inputs;
import java.util.Map;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/api/search")
public class SearchApi {
    private final RetrievalService retrieval;

    public SearchApi(RetrievalService retrieval) {
        this.retrieval = retrieval;
    }

    @GetMapping
    Map<String, Object> search(@RequestParam(required = false) String q, @RequestParam(required = false) String limit) {
        if (q == null) throw Inputs.missing("query", "q");
        String query = Inputs.length("query", "q", q, q, 1, 200).strip();
        int count = limit == null ? 10 : (int) Inputs.number("query", "limit", limit, 1, 20);
        if (query.isEmpty()) throw new HttpError(400, "检索词不能为空");
        return retrieval.display(query, count);
    }
}
