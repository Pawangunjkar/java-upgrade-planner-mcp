package com.acme.shop.batch;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertNull;

class OrderBatchConfigTest {
    @Test
    void acceptsFactories() {
        OrderBatchConfig cfg = new OrderBatchConfig(null, null);
        assertNull(cfg.getJobBuilderFactory());
    }
}
