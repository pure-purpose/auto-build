#pragma once

struct A { virtual ~A() {} };
struct B { virtual ~B() {} };
struct C { virtual ~C() {} };

struct X : A, B, C {
    ~X() override {}
};

A* make_x();
