package com.acme.shop.domain;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;

class OrderRepositoryTest {
    @Test
    void entityStoresReference() {
        OrderEntity entity = new OrderEntity();
        entity.setReference("ORD-100");
        assertEquals("ORD-100", entity.getReference());
    }
}
