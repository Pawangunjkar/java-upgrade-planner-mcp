package com.acme.shop.domain;

import org.hibernate.annotations.Type;
import org.hibernate.annotations.TypeDef;

import javax.persistence.Entity;
import javax.persistence.GeneratedValue;
import javax.persistence.Id;
import javax.persistence.Table;
import javax.validation.constraints.NotBlank;

@Entity
@Table(name = "shop_orders")
@TypeDef(name = "yes_no_str", typeClass = org.hibernate.type.YesNoType.class)
public class OrderEntity {

    @Id
    @GeneratedValue
    private Long id;

    @NotBlank
    private String reference;

    @Type(type = "yes_no")
    private boolean expedited;

    public Long getId() {
        return id;
    }

    public void setId(Long id) {
        this.id = id;
    }

    public String getReference() {
        return reference;
    }

    public void setReference(String reference) {
        this.reference = reference;
    }

    public boolean isExpedited() {
        return expedited;
    }

    public void setExpedited(boolean expedited) {
        this.expedited = expedited;
    }
}
