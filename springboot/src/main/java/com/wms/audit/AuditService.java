package com.wms.audit;

import com.wms.security.RequestContext;
import java.util.List;
import java.util.Map;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;

/** 单据状态机、库存变动与 AI 决策动作的审计留痕。 */
@Service
public class AuditService {
    private final JdbcTemplate jdbc;

    public AuditService(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    public void log(String documentType, Long documentId, String documentNo, String action,
                    Integer fromStatus, Integer toStatus, Long versionBefore, Long versionAfter,
                    RequestContext.Actor actor, String requestId, String detail) {
        jdbc.update("""
                INSERT INTO system.audit_log
                    (document_type, document_id, document_no, action, from_status, to_status,
                     version_before, version_after, actor_id, actor_name, request_id, detail)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, documentType, documentId, documentNo, action, fromStatus, toStatus,
                versionBefore, versionAfter, actor == null ? null : actor.userId(),
                actor == null ? "system" : actor.username(), requestId, detail);
    }

    public List<Map<String, Object>> query(String documentType, Long documentId, int limit) {
        return jdbc.queryForList("""
                SELECT audit_id AS auditId, document_type AS documentType, document_id AS documentId,
                       document_no AS documentNo, action, from_status AS fromStatus, to_status AS toStatus,
                       version_before AS versionBefore, version_after AS versionAfter,
                       actor_id AS actorId, actor_name AS actorName, request_id AS requestId,
                       detail, create_time AS createTime
                FROM system.audit_log
                WHERE (? IS NULL OR document_type = ?) AND (? IS NULL OR document_id = ?)
                ORDER BY audit_id DESC LIMIT ?
                """, documentType, documentType, documentId, documentId, Math.min(Math.max(limit, 1), 200));
    }
}
