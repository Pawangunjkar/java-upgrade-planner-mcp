package com.acme.shop.web;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertNotNull;

class ShopHealthTest {
    @Test
    void filterCanBeInstantiated() {
        assertNotNull(new RequestIdFilter());
    }
}
