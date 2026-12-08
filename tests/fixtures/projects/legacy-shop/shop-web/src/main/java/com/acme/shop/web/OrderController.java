package com.acme.shop.web;

import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class OrderController {
    @RequestMapping("/orders/")
    public String listOrders() {
        return "ok";
    }
}
