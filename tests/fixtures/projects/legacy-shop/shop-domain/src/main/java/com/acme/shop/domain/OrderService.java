package com.acme.shop.domain;

import org.springframework.stereotype.Service;

@Service
public class OrderService {
    private final OrderRepository repository;

    public OrderService(OrderRepository repository) {
        this.repository = repository;
    }

    public OrderEntity createOrder(String reference) {
        OrderEntity entity = new OrderEntity();
        entity.setReference(reference);
        return repository.save(entity);
    }
}
