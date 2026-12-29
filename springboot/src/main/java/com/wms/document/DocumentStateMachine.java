package com.wms.document;

import com.wms.common.BusinessException;
import java.util.Map;
import java.util.Set;

/** 统一单据状态机：0草稿 → 1已提交 → 2已审核 → 3已执行；9已取消。 */
public final class DocumentStateMachine {
    public static final int DRAFT = 0;
    public static final int SUBMITTED = 1;
    public static final int AUDITED = 2;
    public static final int EXECUTED = 3;
    public static final int CANCELLED = 9;

    private static final Map<Integer, Set<Integer>> ALLOWED = Map.of(
            DRAFT, Set.of(SUBMITTED, CANCELLED),
            SUBMITTED, Set.of(AUDITED, DRAFT, CANCELLED),
            AUDITED, Set.of(EXECUTED, CANCELLED),
            EXECUTED, Set.of(),
            CANCELLED, Set.of()
    );

    private DocumentStateMachine() {}

    public static void assertTransition(int from, int to) {
        if (!ALLOWED.getOrDefault(from, Set.of()).contains(to)) {
            throw new BusinessException(409, "单据状态不允许从 " + from + " 流转到 " + to);
        }
    }
}
